"""Check known privacy hazards in an installer without running it.

    python tools/check_installer_privacy.py setup.exe

This checks accounts, known secret formats, local runtime state/developer reports,
and ASCII/UTF-16LE Windows user-directory paths in the project binaries. It complements
payload_audit.py --gate; it does not replace size, dependency or installation tests.
Only entry names and finding categories are printed, never matched values.
"""
from __future__ import annotations

import argparse
import json
import re
import struct
import sys
from pathlib import Path

# The embedded Python distribution can omit the script directory from sys.path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from payload_audit import (SECRET_FILE_NAMES, central_directory, entry_bytes,
                           find_zip, scan_secrets)

ACCOUNT_TEMPLATE = "# Add your own accounts after installation, one name:password per line."
PROJECT_BINARIES = ("DofusFarm.exe", "uninstall.exe", "dofus-net-proxy.exe")
STATE_FILES = frozenset((
    "dofus-network/data/learned_memory.json",
    "dofus-network/data/run_token.json",
    "dofus-network/data/net_status.json",
    "dofus-network/data/session_close_state.json",
))
REPORT_DIRS = ("dofus-network/data/live_test_results", "dofus-network/reports")
WINDOWS_USER_PATH = re.compile(
    rb"(?i)[a-z]:[\\/]+Users[\\/]+[^\\/\x00\r\n]{1,80}[\\/]")
WINDOWS_USER_PATH_UTF16LE = re.compile(
    rb"(?i)[a-z]\x00:\x00(?:[\\/]\x00)+U\x00s\x00e\x00r\x00s\x00"
    rb"(?:[\\/]\x00)+(?:(?![\\/\x00\r\n]\x00).{2}){1,80}[\\/]\x00", re.S)
PROXY_CREDENTIALS = re.compile(
    rb"(?im)(?:[^\s/:=@]+:[^\s/@]+@[^\s]+"
    rb"|^[^\s:#]+:\d+:[^\s:]+:[^\s]+$)")


def has_windows_user_path(data: bytes) -> bool:
    return bool(WINDOWS_USER_PATH.search(data)
                or WINDOWS_USER_PATH_UTF16LE.search(data))


def audit(blob: bytes) -> dict:
    found = find_zip(blob)
    if found is None:
        return {"<payload>": ["missing-payload-zip"]}
    base, count, offset, size = found
    rows = central_directory(blob, base, offset, size, count)
    if len(rows) != count or not rows:
        return {"<payload>": ["invalid-payload-directory"]}
    entries = {row[0].lower(): row for row in rows}
    if len(entries) != len(rows):
        return {"<payload>": ["duplicate-payload-paths"]}

    findings = {}

    def flag(name: str, issue: str) -> None:
        issues = findings.setdefault(name, [])
        if issue not in issues:
            issues.append(issue)

    for row in rows:
        name = row[0].lower()
        if name in STATE_FILES:
            flag(row[0], "machine-runtime-state")
        if any(name == folder or name.startswith(folder + "/")
               for folder in REPORT_DIRS):
            flag(row[0], "development-report")
        if name.rsplit("/", 1)[-1] in SECRET_FILE_NAMES:
            flag(row[0], "operator-secret-file")

    for name in (*PROJECT_BINARIES, "accounts.txt"):
        row = entries.get(name.lower())
        if row is None:
            flag(name, "missing-required-entry")
            continue
        data = entry_bytes(blob, base, row)
        if len(data) != row[2]:
            flag(name, "unreadable-payload-entry")
            continue
        if name == "accounts.txt":
            lines = data.decode("utf-8-sig", errors="replace").splitlines()
            if lines != [ACCOUNT_TEMPLATE]:
                flag(name, "non-template-account-data")
        elif has_windows_user_path(data):
            flag(name, "windows-user-build-path")

    if has_windows_user_path(blob):
        flag("<installer>", "windows-user-build-path")
    for name in ("proxies.txt", "network.ini"):
        row = entries.get(name)
        if row is not None:
            data = entry_bytes(blob, base, row)
            if len(data) != row[2]:
                flag(name, "unreadable-payload-entry")
            elif PROXY_CREDENTIALS.search(data):
                flag(name, "proxy-credentials")

    for name, issues in scan_secrets(blob, base, rows).items():
        for issue in issues:
            flag(name, issue)
    return {name: sorted(issues) for name, issues in sorted(findings.items())}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("installer", nargs="?", default="setup.exe", type=Path)
    args = parser.parse_args(argv)
    try:
        findings = audit(args.installer.read_bytes())
    except OSError:
        findings = {"<installer>": ["cannot-read-installer"]}
    except (ValueError, IndexError, OverflowError, struct.error):
        findings = {"<payload>": ["invalid-payload"]}
    print(json.dumps({"ok": not findings, "findings": findings}, indent=2))
    return 0 if not findings else 1


if __name__ == "__main__":
    raise SystemExit(main())
