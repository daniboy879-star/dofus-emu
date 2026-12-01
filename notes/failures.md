# Failures and exact errors

Recorded once per approach. No approach is retried unchanged.

## 2026-12-01 — git status in this workspace

Command: `git status --short --branch` in `/home/sao/Documents/dofus-emu`

Exact error:

```
git-lfs filter-process: line 1: git-lfs: command not found
error: could not read greeting from subprocess 'git-lfs filter-process'
error: initialization for subprocess 'git-lfs filter-process' failed
fatal: dofus-network/data/transitions_temporal/test.jsonl: clean filter 'lfs' failed
```

Impact: git state cannot be queried with LFS filters active. Not retried.

## 2026-12-01 — proto extractor module resolution

Command: `DOFUS_CLIENT_VERSION=e2725d96ce82 node proto/extract_protocol.js`

Exact error:

```
Error: Cannot find module '@babel/parser'
Require stack:
- /home/sao/Documents/dofus-emu/proto/extract_protocol.js
    at Module._resolveFilename (node:internal/modules/cjs/loader:1603:15)
...
  code: 'MODULE_NOT_FOUND'
```

Cause: `@babel/parser` was installed in `capture/node_modules`, not repo root. Fixed by running with `NODE_PATH=/home/sao/Documents/dofus-emu/capture/node_modules`; not retried with same command.

## 2026-12-01 — guest OAuth authorize blocked by WAF (measured)

Command:

```bash
python3 -c "import requests,..."  # POST /token/create-guest then GET /login/ankama-guest
```

Observed result: `POST /token/create-guest` returned `200` with a guest token. `GET /login/ankama-guest?...` returned `HTTP 202` with an AWS WAF JS challenge page (`window.awsWafCookieDomainList`, challenge script) instead of a code redirect. Headless deeplink watcher (`auth/deeplink.js`, 45s) captured no `dofustouch://authorized` navigation; last URL remained the guest authorize URL.

Impact: fully unattended guest-account provisioning/login is blocked in this environment without a WAF-capable browser solve. Token exchange/refresh code is implemented (`auth/exchange.py`, `auth/refresh.py`, `auth/auth.py`); first-login code capture requires human/browser handoff.

## 2026-12-01 — headless client smoke: no live game WS frames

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
