#!/usr/bin/env python3
"""Scan files or stdin for secret-like values and redact or report them.

Patterns covered (case-insensitive key/name matching, value redaction):
  - ticket
  - access_token / refresh_token
  - apiKey / api_key / apikey / x-api-key
  - Authorization: Bearer <token>

Exit 0 when no findings (report mode) or after successful redaction.
Exit 1 when findings are reported or permission checks fail.
"""
from __future__ import annotations

import argparse
import os
import re
import stat
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Iterator

# Key/value patterns. We keep value capture conservative to avoid redacting
# placeholders like [REDACTED] or null.
SECRET_KEY_RE = re.compile(
    r"(?P<prefix>"
    r"\b(?P<key>ticket|access_token|refresh_token|api[_-]?key|x-api-key)"
    r"\b(?P<sep>\s*[:=]\s*)"
    r")"
    r"(?P<quote>[\"']?)"
    r"(?P<value>(?!\[?REDACTED\b)(?!<REDACTED)(?!null\b)(?!none\b)(?!true\b)(?!false\b)"
    r"[A-Za-z0-9._\-+/=]{8,})"
    r"(?P=quote)",
    re.IGNORECASE,
)

BEARER_RE = re.compile(
    r"(?P<prefix>\bAuthorization\b\s*[:=]\s*[\"']?Bearer\s+)"
    r"(?P<value>(?!\[?REDACTED\b)(?!<REDACTED)[A-Za-z0-9._\-+/=]{8,})",
    re.IGNORECASE,
)

# JSON-style "key": "value" where key is a secret-bearing key (whole token/segment).
JSON_SECRET_RE = re.compile(
    r"(?P<prefix>[\"'](?P<key>"
    r"(?:[A-Za-z0-9_.-]*[._-])?"  # optional prefix segment
    r"(?:ticket|access_token|refresh_token|api[_-]?key|x-api-key)"
    r"(?:[._-][A-Za-z0-9_.-]*)?"  # optional suffix segment
    r")[\"']\s*:\s*)"
    r"(?P<quote>[\"'])"
    r"(?P<value>(?!(?:\[?REDACTED\b|<REDACTED>|null|none|true|false))[^\"]{8,})"
    r"(?P=quote)",
    re.IGNORECASE,
)

REDACTION = "[REDACTED]"


@dataclass
class Finding:
    source: str
    line: int
    key: str
    kind: str
    preview: str

    def render(self) -> str:
        return f"{self.source}:{self.line}: {self.kind} key={self.key} {self.preview}"


def _is_placeholder(value: str) -> bool:
    v = value.strip().strip("\"'").lower()
    return (
        not v
        or v in {"null", "none", "true", "false", "0"}
        or "redacted" in v
        or v.startswith("<") and v.endswith(">")
        or v.startswith("${") and v.endswith("}")
        or v.startswith("{{") and v.endswith("}}")
        or set(v) <= {"*", "x", "X", "-", "_", "."}
    )


def _preview(line: str, match: re.Match[str]) -> str:
    s = match.start()
    e = match.end()
    before = line[max(0, s - 20):s]
    after = line[e:e + 20]
    snippet = (before + REDACTION + after).strip()
    snippet = re.sub(r"\s+", " ", snippet)
    return snippet[:160]


def scan_text(text: str, source: str = "<stdin>") -> tuple[str, list[Finding]]:
    findings: list[Finding] = []
    redacted_lines: list[str] = []

    patterns: list[tuple[re.Pattern[str], str]] = [
        (JSON_SECRET_RE, "json_secret"),
        (SECRET_KEY_RE, "secret_kv"),
        (BEARER_RE, "bearer"),
    ]

    for lineno, line in enumerate(text.splitlines(keepends=True), 1):
        new_line = line
        line_findings: list[Finding] = []

        # Apply redactions from right to left to preserve offsets.
        matches: list[tuple[re.Match[str], str]] = []
        for pat, kind in patterns:
            for m in pat.finditer(line):
                value = m.groupdict().get("value", "")
                if _is_placeholder(value):
                    continue
                matches.append((m, kind))

        # Deduplicate overlapping matches by span, prefer longer/more specific.
        filtered: list[tuple[re.Match[str], str]] = []
        for m, kind in sorted(matches, key=lambda x: (x[0].start(), -(x[0].end() - x[0].start()))):
            if any(not (m.end() <= fm.start() or m.start() >= fm.end()) for fm, _ in filtered):
                continue
            filtered.append((m, kind))

        for m, kind in sorted(filtered, key=lambda x: x[0].start(), reverse=True):
            gd = m.groupdict()
            key = gd.get("key") or ("Authorization" if kind == "bearer" else "secret")
            line_findings.append(Finding(source=source, line=lineno, key=key, kind=kind, preview=_preview(line, m)))
            value = gd.get("value", "")
            start, end = m.span("value")
            new_line = new_line[:start] + REDACTION + new_line[end:]

        if line_findings:
            # Keep findings in source order.
            findings.extend(reversed(line_findings))
        redacted_lines.append(new_line)

    return "".join(redacted_lines), findings


def iter_input_files(paths: list[str]) -> Iterator[Path]:
    for raw in paths:
        p = Path(raw)
        if p.is_dir():
            for child in sorted(p.rglob("*")):
                if child.is_file():
                    yield child
        else:
            yield p


def check_mode_600(path: Path) -> tuple[bool, str]:
    """Return (ok, message) for chmod 600/owner-rw-only check."""
    try:
        st = path.stat()
    except FileNotFoundError:
        return False, f"{path}: missing"
    except OSError as e:
        return False, f"{path}: stat error: {e}"
    mode = stat.S_IMODE(st.st_mode)
    # Require owner read/write only; no group/other bits.
    ok = mode == 0o600
    return ok, f"{path}: mode={oct(mode)} {'OK' if ok else 'EXPECTED 0o600'}"


def redact_file(path: Path, *, write: bool) -> tuple[list[Finding], bool]:
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return [], False
    except OSError:
        return [], False
    redacted, findings = scan_text(text, str(path))
    changed = redacted != text
    if changed and write:
        path.write_text(redacted, encoding="utf-8")
    return findings, changed


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("paths", nargs="*", help="Files or directories to scan. Reads stdin when omitted.")
    ap.add_argument("--redact", action="store_true", help="Redact findings in-place for file inputs.")
    ap.add_argument("--check-perms", action="store_true", help="Check that inputs have chmod 600.")
    ap.add_argument("--json", action="store_true", help="Emit findings as JSON lines.")
    ap.add_argument("--quiet", action="store_true", help="Suppress finding lines; use exit code only.")
    args = ap.parse_args(argv)

    findings: list[Finding] = []
    changed_files: list[str] = []
    perm_failures: list[str] = []

    if args.paths:
        for path in iter_input_files(args.paths):
            if not path.exists():
                print(f"MISS: {path}")
                findings.append(Finding(str(path), 0, "path", "missing", "file missing"))
                continue
            if args.check_perms and path.is_file():
                ok, msg = check_mode_600(path)
                if not ok:
                    perm_failures.append(msg)
                    if not args.quiet:
                        print(f"PERM: {msg}")
                elif not args.quiet:
                    print(f"PERM: {msg}")
            f, changed = redact_file(path, write=args.redact)
            findings.extend(f)
            if changed and args.redact:
                changed_files.append(str(path))
    else:
        text = sys.stdin.read()
        redacted, f = scan_text(text, "<stdin>")
        findings.extend(f)
        if args.redact:
            sys.stdout.write(redacted)
        elif not args.quiet:
            # In report mode with stdin, don't echo content; just findings below.
            pass

    if not args.quiet:
        for fnd in findings:
            if args.json:
                import json

                print(json.dumps(fnd.__dict__, ensure_ascii=False))
            else:
                print(f"FINDING: {fnd.render()}")

    if args.redact and changed_files and not args.quiet:
        for p in changed_files:
            print(f"REDACTED: {p}")

    if not args.quiet:
        mode = "redact" if args.redact else "report"
        print(
            f"SUMMARY: mode={mode} findings={len(findings)} changed={len(changed_files)} perm_failures={len(perm_failures)}"
        )

    if perm_failures:
        return 1
    if findings and not args.redact:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
