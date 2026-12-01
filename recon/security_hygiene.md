# Security Hygiene

## Scope

Owned changes for this pass:
- `tools/scrub_secrets.py` (new)
- `.gitignore` (session/secret patterns added if missing)
- `recon/security_hygiene.md` (this report)

## Secret Scrubber

`tools/scrub_secrets.py` scans files/directories or stdin for secret-like patterns and reports or redacts them.

Covered patterns:
- `ticket`
- `access_token` / `refresh_token`
- `apiKey` / `api_key` / `apikey` / `x-api-key`
- `Authorization: Bearer <token>`

Behavior:
- Report mode (default): prints `FINDING:` lines with file:line, key, and redacted preview; exits 1 if findings exist.
- `--redact`: rewrites matching values as `[REDACTED]` in file inputs; stdin with `--redact` emits redacted content to stdout.
- `--check-perms`: runs chmod 600 check on file inputs; exits 1 on permission failures.
- Placeholder values containing `REDACTED`, `<...>`, `${...}`, `{{...}}`, `null/none/true/false` are ignored.

chmod 600 helper:
- `check_mode_600(path)` returns `(ok, message)` and is used by `--check-perms`.
- Expected mode: `0o600` (owner read/write only).

Usage:

```bash
python3 tools/scrub_secrets.py recon/
python3 tools/scrub_secrets.py --check-perms recon/session.json
python3 tools/scrub_secrets.py --redact path/to/file.json
cat file.json | python3 tools/scrub_secrets.py
```

## .gitignore Coverage

Verified/added session/secret patterns:

| Pattern | Status | Notes |
|---|---|---|
| `/recon/sessions/*/session.local.json` | present | existing pattern |
| `/recon/sessions/**/session.local.json` | added | covers nested session dirs |
| `/recon/session.json` | added | session bundle secret file |
| `/recon/auth_ok.md` | added | defensive; should not contain secrets |
| `*.ticket` | added | ticket artifacts |
| `*.token` | added | token artifacts |

## Verification

### Files checked

- `recon/auth_ok.md`: **missing** (no file to scan). No secret content verified by absence; pattern added defensively.
- `recon/session.json`: **missing**.
- `recon/sessions/**/session.local.json`: **no `recon/sessions/` directory present**.
- `recon/session.template.json`: present; contains `[REDACTED_TICKET]` placeholder only. Scrubber reports 0 findings.

### Scrub scan

Command:

```bash
python3 tools/scrub_secrets.py recon/
```

Result: `SUMMARY: mode=report findings=0 changed=0 perm_failures=0`

Initial scan exposed false positives in localization dictionaries where UI keys contained `secureApiKey` (not a secret key). The scrubber key matcher was tightened to require secret key tokens as whole segments; rescan is clean.

### Permission check sample

Command:

```bash
python3 tools/scrub_secrets.py --check-perms recon/session.template.json
```

Result: `mode=0o644 EXPECTED 0o600`, `perm_failures=1`. Template is non-secret; real session/secret files should be `chmod 600`.

### Py_compile

Command:

```bash
python3 -m py_compile tools/scrub_secrets.py
```

Result: `OK`.

## Findings / Risks

- No real secret values detected by pattern scan in `recon/`.
- `recon/auth_ok.md` does not exist; if created, it must not contain tickets/tokens/api keys and is now gitignored defensively.
- Session secret files (`recon/session.json`, `recon/sessions/**/session.local.json`) are absent; gitignore covers them for future captures.
- Generic `*.ticket`/`*.token` ignores are broad by request; confirm no legitimate tracked assets use these suffixes.
