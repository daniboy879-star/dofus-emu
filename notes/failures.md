# Failures and exact errors

Recorded once per approach. No approach is retried unchanged.

## 2026-12-03 — git state and LFS

Command: `git status --short --branch` in `/home/sao/Documents/dofus-emu`

Impact: git-lfs filter-process may fail if git-lfs is not installed. The repository had a history rewrite on 2026-11-07 that reduced `.git` size and moved documents to `docs/archive/`. If LFS is needed, install git-lfs or use `--no-lfs`.

## 2026-12-03 — proto extractor module resolution

Command: `DOFUS_CLIENT_VERSION=e2725d96ce82 node proto/extract_protocol.js`

Cause: `@babel/parser` was installed in `capture/node_modules`, not repo root. Fixed by running with `NODE_PATH=/home/sao/Documents/dofus-emu/capture/node_modules`. The `proto/` directory contains schema extraction tools that require Node.js dependencies from the capture directory.

## 2026-12-03 — guest OAuth authorize blocked by WAF (measured)

Command:

```bash
python3 -c "import requests,..."  # POST /token/create-guest then GET /login/ankama-guest
```

Observed result: `POST /token/create-guest` returned `200` with a guest token. `GET /login/ankama-guest?...` returned `HTTP 202` with an AWS WAF JS challenge page (`window.awsWafCookieDomainList`, challenge script) instead of a code redirect. Headless deeplink watcher (`auth/deeplink.js`, 45s) captured no `dofustouch://authorized` navigation; last URL remained the guest authorize URL.

Impact: fully unattended guest-account provisioning/login is blocked in this environment without a WAF-capable browser solve. Token exchange/refresh code is implemented (`auth/exchange.py`, `auth/refresh.py`, `auth/auth.py`); first-login code capture requires human/browser handoff.

## 2026-12-03 — headless client smoke: no live game WS frames

Command: `DOFUS_INSTANCE=selftest2 ... timeout 30 node capture/driver.js` against `http://127.0.0.1:8765/standalone.html?capture=1&appVersion=3.14.3&buildVersion=1.74.8&versionCode=3014003`

Observed log tail:

```
[driver ...] console.log: [capture] hook installed {"instance":"selftest2","generation":"web-boot","pageSeq":0,"dropped":0,...}
[driver ...] console.log: [CordovaShim] Standalone Cordova environment shim initializing...
[driver ...] console.log: [CordovaShim] Dispatching deviceready event...
[driver ...] log.error: Failed to load resource: the server responded with a status of 404 (Not Found)
[driver ...] duration elapsed, stopping
```

Impact: capture hook installed, but no live Dofus game-server WebSocket frames were captured in the 20s smoke (no authenticated session/live server connectivity). Capture pipeline verified instead with synthetic wire smoke tests (`wire/smoke`, `play_smoke.jsonl`, `playtime.jsonl`, `unknown.jsonl`) and collector kill -9 resume test.

## 2026-12-03 — reconciliation with coverage.md and server scaffold

- **Emulator status**: `coverage.md` now documents that `server/` provides a loopback Primus scaffold (M0 `/__identity`, M3 policy core, verified SMOKE-OK). The original "no emulator in this repository" verdict is outdated; a local scaffold exists.
- **T1–T6 remain UNSUPPORTED** for production client → local session, but the server scaffold is a working foundation for M0/M3 verification.
- **Harness validation**: bridge-based directive POST to `127.0.0.1:8893` is functional; `node harness.js selftest` → `BRIDGE-OK`. Raw-Primus + crypto blockers removed; `login` NOT encrypted; order/names corrected from `client/beautified`; `HelloGame`, `ProtocolRequired`, `CharactersList`, `CharacterSelectedSuccess` all present in current code.
- **Known gaps**: `KNOWN_GAPS.md` G5 (forecaster dark), G6 (verifier head circular), G8 (test gate removed) still apply. M1a-1 (unmodified client + real login, synthetic=false) still not verifiable without production capture.