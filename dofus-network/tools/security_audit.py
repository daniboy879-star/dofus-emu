"""Security audit: scan the tree for committed secrets, with or without GitGuardian.

Two engines, one report:

* **GitGuardian** (``pygitguardian``) when ``GITGUARDIAN_API_KEY`` is set.
  Findings come from GitGuardian's own detectors, so a clean remote scan is
  the stronger claim. ``--remote`` forces this mode and fails when the key is
  missing instead of silently downgrading.
* **Local rules** otherwise. High-signal patterns only (private key blocks,
  cloud/provider key formats, credential assignments, and this project's own
  session-ticket shape). They exist so the audit still runs offline and in CI
  without a paid key; they are not a replacement for the remote engine.

Neither mode ever prints a secret. A finding reports file, line and rule with a
constant ``[redacted]`` preview: an audit log is itself a file people paste into
issues, and a length or a prefix narrows a short secret far too much.

    python tools/security_audit.py                     # auto: remote if key, else local
    python tools/security_audit.py --local             # rules only
    python tools/security_audit.py --remote --json     # CI gate with a key
    python tools/security_audit.py --path data --local # one subtree

Exit code is 0 when clean, 1 when any finding is reported, 2 on a setup error
(a forced remote scan with no key, an API rejection, an oversized document, or
an unwritable report path).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from fnmatch import fnmatch
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

# The code lives in dofus-network, but the repository is the outer Git root.
# Scanning only the inner directory left every host/C#/client file unscanned.
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def _git_root(start: Path) -> Path:
    try:
        out = subprocess.run(
            ["git", "-C", str(start), "rev-parse", "--show-toplevel"],
            capture_output=True, text=True, check=True)
        top = out.stdout.strip()
        if top:
            return Path(top)
    except (OSError, subprocess.CalledProcessError):
        pass
    return start


REPO_ROOT = _git_root(PROJECT_ROOT)

from agent.observe import _SECRET_ARG  # the project's own credential-name rule

# -- what is scanned -------------------------------------------------------

SKIP_DIRS = {
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".pytest_cache",
    ".mypy_cache", ".ruff_cache", "venv", ".venv", "env", "dist", "build",
    "asset_cache", "proxy_cache", ".freebuff", ".workbuddy-ai",
    ".cloud-attachments", "runtimes", "bin",
}
# Model weights, archives, media and data blobs are not text. A secret inside
# a binary is a different tool's problem (and a finding we cannot fix here).
SKIP_SUFFIXES = {
    ".onnx", ".pkl", ".pt", ".pth", ".ckpt", ".safetensors", ".npz", ".npy",
    ".parquet", ".arrow", ".zip", ".gz", ".tar", ".bz2", ".xz", ".7z",
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".ico", ".webp", ".pdf",
    ".exe", ".dll", ".so", ".dylib", ".pdb", ".class", ".jar", ".wasm",
    ".ttf", ".woff", ".woff2", ".eot", ".mp3", ".mp4", ".wav", ".webm",
    ".db", ".sqlite", ".sqlite3", ".pyc", ".pyo",
}
MAX_FILE_BYTES = 4 * 1024 * 1024     # a text file larger than this is data
MAX_REMOTE_BYTES = 1024 * 1024       # GitGuardian's per-document limit
REMOTE_BATCH = 20                    # multi_content_scan maximum
SNIFF_BYTES = 8192                   # NUL byte in the head means binary

# A finding keeps the file, line and rule; the value is never echoed.
REDACTED = "[redacted]"


def _redact(value: str) -> str:
    return REDACTED


# -- local rules -----------------------------------------------------------
#
# Each rule is (id, severity, compiled pattern, capturing group holding the
# secret). Patterns are deliberately narrow: a scanner that fires on
# `password = os.environ[...]` trains people to ignore it.

_LOCAL_RULES: List[Tuple[str, str, re.Pattern, int]] = [
    ("private-key-block", "critical",
     re.compile(r"(-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----)"), 1),
    ("aws-access-key-id", "critical",
     re.compile(r"\b(AKIA[0-9A-Z]{16})\b"), 1),
    ("aws-secret-assignment", "critical",
     re.compile(r"(?i)aws_?secret_?access_?key\s*[:=]\s*['\"]?([A-Za-z0-9/+]{40})"), 1),
    ("github-token", "critical",
     re.compile(r"\b(gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{20,})\b"), 1),
    ("gitlab-token", "critical",
     re.compile(r"\b(glpat-[A-Za-z0-9_\-]{20,})\b"), 1),
    ("slack-token", "critical",
     re.compile(r"\b(xox[baprs]-[A-Za-z0-9\-]{10,})\b"), 1),
    ("google-api-key", "high",
     re.compile(r"\b(AIza[0-9A-Za-z\-_]{35})\b"), 1),
    ("stripe-live-key", "critical",
     re.compile(r"\b(sk_live_[0-9A-Za-z]{20,})\b"), 1),
    ("jwt", "medium",
     re.compile(r"\b(eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,})\b"), 1),
    # This project's own shape: AuthenticationTicketMessage carries a live
    # session ticket under "ticket". Already-redacted values do not match.
    ("dofus-session-ticket", "critical",
     re.compile(r'"ticket"\s*:\s*"(?!\[redacted\])([A-Za-z0-9+/=_\-]{16,})"'), 1),
    # A credential-shaped name assigned a literal on its own line. Anchoring at
    # the line start and constraining the value to a token alphabet keeps code
    # such as `logger = logging.getLogger(...)` or `self._order = [...]` out:
    # those were 90% of the first version's findings. JSON, YAML and .env all
    # reach this rule because the key, colon/equal and quotes are optional.
    ("credential-assignment", "high",
     re.compile(
         r"(?im)^[ \t]*[{]?[ \t]*[\"']?(?P<key>[A-Za-z0-9_.$@\-]{1,64})[\"']?[ \t]*[:=][ \t]*"
         r"[\"']?(?P<value>[A-Za-z0-9+/=_\-]{16,})[\"']?[ \t]*[},]?[ \t]*$"), 0),
]
_PLACEHOLDER = re.compile(
    r"(?i)^(?:change ?me|your[_-]?\w*|example\w*|placeholder|dummy|xxx+|test\w*|"
    r"none|null|redacted|\.\.\.|\$\{.*\}|\{\{.*\}\}|<.*>|0+|a+|1+)$")


def _is_placeholder(value: str) -> bool:
    return bool(_PLACEHOLDER.match(value.strip())) or value.strip().startswith("$")


def _is_secret_name(key: str) -> bool:
    """True when a JSON/YAML/env key names a credential."""
    key = key.strip().strip("'\"").strip().lower()
    if not key:
        return False
    if _SECRET_ARG.match(key):
        return True
    # Compound names are the common case outside Python assignments:
    # db_password, client_secret, aws_secret_access_key, X-Api-Key.
    tokens = [t for t in re.split(r"[^a-z0-9]+|_", key) if t]
    if tokens and _SECRET_ARG.match(tokens[-1]):
        return True
    return key.endswith(("apikey", "accesskey", "privatekey"))


def _iter_files(root: Path, only: Optional[Path]) -> Iterable[Path]:
    """Text-shaped files under ``root`` (or one file/dir when ``only`` is given).

    Git-aware when the root is a repository: ``git ls-files`` plus untracked
    non-ignored files, so the scan sees what a commit would, not last week's
    build output.
    """
    if only is not None:
        if only.is_file():
            yield only
            return
        root = only

    try:
        listed = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-z", "--cached", "--others",
             "--exclude-standard"],
            capture_output=True, check=True)
        names = [n for n in listed.stdout.split(b"\0") if n]
        for raw in names:
            path = root / raw.decode("utf-8", "replace")
            if path.is_file():
                yield path
        return
    except (OSError, subprocess.CalledProcessError):
        pass  # not a repository (or no git): fall through to a walk

    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for name in sorted(filenames):
            yield Path(dirpath) / name


def _read_text(path: Path) -> Optional[str]:
    """The file as text, or None when it is too large, binary, or unreadable."""
    if path.suffix.lower() in SKIP_SUFFIXES:
        return None
    if any(part in SKIP_DIRS for part in path.parts):
        return None
    try:
        size = path.stat().st_size
    except OSError:
        return None
    if size == 0 or size > MAX_FILE_BYTES:
        return None
    try:
        with path.open("rb") as handle:
            head = handle.read(SNIFF_BYTES)
    except OSError:
        return None
    if b"\0" in head:
        return None
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _relpath(path: Path, root: Path) -> str:
    try:
        return str(path.relative_to(root))
    except ValueError:
        return str(path)


def _ignored_patterns(root: Path) -> List[str]:
    """Read the repository's `.gitguardian.yaml` ignored-paths list.

    The direct API does not apply repository configuration the way ggshield
    does, so the same paths must be filtered explicitly or the local and remote
    engines disagree about what the project already decided is not a secret.
    """
    patterns: List[str] = []
    cfg = root / ".gitguardian.yaml"
    if not cfg.is_file():
        return patterns
    try:
        in_block = False
        for raw in cfg.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw.strip()
            if re.match(r"^ignored-paths\s*:", line):
                in_block = True
                continue
            if in_block:
                m = re.match(r'^-\s*"?([^"#]+)"?\s*$', line)
                if m:
                    patterns.append(m.group(1).strip())
                elif line and not line.startswith("#"):
                    in_block = False
    except OSError:
        pass
    return patterns


def _is_ignored(rel: str, patterns: Sequence[str]) -> bool:
    rel = rel.replace("\\", "/")
    name = rel.rsplit("/", 1)[-1]
    return any(fnmatch(rel, pat) or fnmatch(name, pat) for pat in patterns)


def scan_paths(only: Optional[Path] = None,
               root: Path = REPO_ROOT) -> Tuple[List[Dict[str, Any]], int]:
    """Run the local rules over every text file. Returns (findings, files read)."""
    findings: List[Dict[str, Any]] = []
    ignored = _ignored_patterns(root)
    read = 0
    for path in _iter_files(root, only):
        shown = _relpath(path, root)
        if _is_ignored(shown, ignored):
            continue
        text = _read_text(path)
        if text is None:
            continue
        read += 1
        for rule_id, severity, pattern, group in _LOCAL_RULES:
            for match in pattern.finditer(text):
                if rule_id == "credential-assignment":
                    key = match.group("key") or ""
                    if not _is_secret_name(key):
                        continue
                    value = match.group("value") or ""
                    # A bare `"key": "SomeIdentifier"` is data, not a credential.
                    # The generic names only count when the value also looks like
                    # a token rather than an identifier.
                    if (key.strip("'\"").lower() in ("key", "pass", "salt")
                            and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value)):
                        continue
                else:
                    value = match.group(group) or ""
                if not value or _is_placeholder(value):
                    continue
                line = text.count("\n", 0, match.start()) + 1
                findings.append({
                    "engine": "local",
                    "rule": rule_id,
                    "severity": severity,
                    "file": shown,
                    "line": line,
                    "match": _redact(value),
                })
    return findings, read


# -- GitGuardian -----------------------------------------------------------

def scan_remote(only: Optional[Path] = None, root: Path = REPO_ROOT,
                api_key: Optional[str] = None) -> Tuple[List[Dict[str, Any]], int]:
    """Scan through the GitGuardian API with ``pygitguardian``.

    Raises RuntimeError when the client, key, transport or API answer is not a
    usable scan result. A ``Detail`` (HTTP 401/403/429/500) is never treated as
    a clean tree: the old code read a non-existent ``policy_break`` attribute
    from it and reported zero findings.
    """
    key = api_key or os.environ.get("GITGUARDIAN_API_KEY") or os.environ.get("GG_API_KEY")
    if not key:
        raise RuntimeError(
            "no GITGUARDIAN_API_KEY (or GG_API_KEY) in the environment")
    try:
        from pygitguardian import GGClient
        from pygitguardian.models import Detail, MultiScanResult, ScanResult
    except ImportError as exc:  # pragma: no cover - packaging error, not a scan result
        raise RuntimeError("pygitguardian is not installed: %s" % exc) from exc

    client = GGClient(api_key=key)
    ignored = _ignored_patterns(root)
    documents: List[Dict[str, str]] = []
    for path in _iter_files(root, only):
        shown = _relpath(path, root)
        if _is_ignored(shown, ignored):
            continue
        text = _read_text(path)
        if text is None:
            continue
        size = len(text.encode("utf-8"))
        if size > MAX_REMOTE_BYTES:
            # Fail closed and name the file. Silently skipping it would let the
            # remote engine report "clean" over a document it never scanned.
            raise RuntimeError(
                "document exceeds GitGuardian's 1 MiB limit: %s (%d bytes)"
                % (shown, size))
        documents.append({"filename": shown, "document": text})

    findings: List[Dict[str, Any]] = []
    sent = len(documents)
    for start in range(0, sent, REMOTE_BATCH):
        batch = documents[start:start + REMOTE_BATCH]
        try:
            result = client.multi_content_scan(batch, all_secrets=True)
        except Exception as exc:  # noqa: BLE001 - transport failure is setup error
            raise RuntimeError("GitGuardian scan failed: %s" % exc) from exc

        if isinstance(result, Detail):
            raise RuntimeError(
                "GitGuardian rejected the scan (HTTP %s): %s"
                % (getattr(result, "status_code", "?"),
                   getattr(result, "detail", "no detail")))
        if not isinstance(result, MultiScanResult):
            raise RuntimeError(
                "GitGuardian returned an unexpected result type: %s"
                % type(result).__name__)

        for index, scan in enumerate(result.scan_results):
            if not isinstance(scan, ScanResult):
                raise RuntimeError(
                    "GitGuardian returned a non-scan entry for %s"
                    % batch[index]["filename"])
            shown = getattr(scan, "filename", None) or batch[index]["filename"]
            for brk in getattr(scan, "policy_breaks", None) or []:
                matches = getattr(brk, "matches", None) or []
                line = None
                preview = ""
                if matches:
                    first = matches[0]
                    line = getattr(first, "line_start", None)
                    preview = str(getattr(first, "match", "") or "")
                findings.append({
                    "engine": "gitguardian",
                    "rule": getattr(brk, "break_type", "unknown"),
                    "severity": "critical" if getattr(brk, "validity", None) == "valid" else "high",
                    "file": shown,
                    "line": line,
                    "match": _redact(preview),
                })
    return findings, sent


# -- reporting -------------------------------------------------------------

def _print_report(findings: Sequence[Dict[str, Any]], files: int,
                  engine: str) -> None:
    print("engine: %s" % engine)
    print("files scanned: %d" % files)
    if not findings:
        print("\nno findings")
        return
    print("\n%d finding(s):\n" % len(findings))
    for row in findings:
        location = row["file"]
        if row.get("line") is not None:
            location += ":%s" % row["line"]
        print("  [%s] %-14s %s" % (row["severity"], row["rule"], location))
        print("      value: %s" % row["match"])


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Secret audit for the repository")
    ap.add_argument("--path", default=None,
                    help="Only scan this file or directory (default: repository)")
    ap.add_argument("--local", action="store_true",
                    help="Force the local rule engine")
    ap.add_argument("--remote", action="store_true",
                    help="Force the GitGuardian engine; fails without a key")
    ap.add_argument("--json", action="store_true", help="Machine-readable output")
    ap.add_argument("--report", default=None,
                    help="Also write the JSON report to this path")
    args = ap.parse_args(argv)

    root = REPO_ROOT
    only = (Path(args.path).resolve() if args.path else None)
    if only is not None and not only.exists():
        print("no such path: %s" % only, file=sys.stderr)
        return 2
    if args.local and args.remote:
        print("--local and --remote are exclusive", file=sys.stderr)
        return 2

    engine = "local"
    findings: List[Dict[str, Any]] = []
    files = 0
    if args.remote or (not args.local and
                       (os.environ.get("GITGUARDIAN_API_KEY")
                        or os.environ.get("GG_API_KEY"))):
        try:
            findings, files = scan_remote(only, root)
            engine = "gitguardian"
        except RuntimeError as exc:
            print("remote scan unavailable: %s" % exc, file=sys.stderr)
            return 2
    else:
        try:
            findings, files = scan_paths(only, root)
        except RuntimeError as exc:
            print("local scan failed: %s" % exc, file=sys.stderr)
            return 2

    report = {"schema": "security_audit.v1", "engine": engine,
              "files_scanned": files, "findings": list(findings)}
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        _print_report(findings, files, engine)
    if args.report:
        try:
            target = Path(args.report)
            if target.parent and not target.parent.exists():
                raise FileNotFoundError(
                    "report directory does not exist: %s" % target.parent)
            target.write_text(json.dumps(report, indent=2), encoding="utf-8")
        except OSError as exc:
            print("could not write report: %s" % exc, file=sys.stderr)
            return 2
        # Keep stdout a single JSON document in --json mode; the confirmation
        # belongs on stderr there.
        print("[report] written to %s" % args.report,
              file=sys.stderr if args.json else sys.stdout)
    return 1 if findings else 0


if __name__ == "__main__":
    raise SystemExit(main())
