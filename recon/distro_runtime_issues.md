# Linux distro/runtime issues

Date: 2026-12-01  
Scope (owned only): `capture/supervise.sh`, `scripts/*.sh`, `tools/*.sh`, `desktop/*.sh`, `Makefile`  
Not touched: `install.sh` (other agent may own).

## Environment / checks

- `shellcheck`: not installed (`which shellcheck` -> not found).
- Syntax checks: `bash -n capture/supervise.sh scripts/apply-zram.sh tools/install-linux-handler.sh` -> all `ok`.
- Runtime deps present on this host: `/usr/bin/bash`, `/usr/bin/python3`, `/usr/bin/node`, `/usr/bin/npm`, `/usr/bin/xvfb-run`, `/usr/bin/chromium`. No `google-chrome*` in PATH.
- Git modes observed: `capture/supervise.sh` 100755, `scripts/apply-zram.sh` 100755 in HEAD but had non-executable working-tree mode on this host; `tools/install-linux-handler.sh` 100755.
- No `desktop/*.sh`, no `Makefile`, no additional `tools/*.sh` or `scripts/*.sh` found. No systemd unit files (`*.service`/`*systemd*`) found in repo.

## Findings and fixes

### 1) `capture/supervise.sh` - missing runtime dirs, hardcoded path comment, missing dep checks

**Evidence**
- `capture/supervise.sh:7` used `LOCK="/tmp/opencode/dofus-capture-${INSTANCE}.lock"` and immediately `exec 9>"$LOCK"` without `mkdir -p /tmp/opencode`. On hosts where `/tmp/opencode` is absent, supervisor fails before acquiring lock.
- `capture/supervise.sh:20` appended to `$ROOT_DIR/capture/logs/supervise.log` without ensuring `capture/logs/` exists.
- Comment had hardcoded absolute path: `nohup /home/sao/Documents/dofus-emu/capture/supervise.sh ...`
- No checks for `python3`/`node`; missing deps would cause restart loops or immediate failure. Prompt concern: xvfb/chromium/headless deps. `capture/driver.js` launches Chromium with `--headless=new` and default `DOFUS_CHROME || '/usr/bin/chromium'` (outside owned scope); supervisor did not validate/discover Chromium.

**Fix applied**
- Create `LOCK_DIR=/tmp/opencode` and `LOG_DIR=$ROOT_DIR/capture/logs` via `mkdir -p`.
- Replaced hardcoded path comment with `./capture/supervise.sh`.
- Added required-command checks for `python3` and `node` (fail fast with clear stderr).
- Added Chromium discovery (`DOFUS_CHROME` or first of `chromium chromium-browser google-chrome-stable google-chrome`); warns if none found. Driver still owns actual launch flags.
- Added note: `xvfb-run` normally unnecessary because driver uses `--headless=new`; manual `xvfb-run` remains fallback.

**Residual / out-of-scope**
- `capture/driver.js` hardcodes `/usr/bin/chromium` fallback and assumes Chromium supports flags used; supervisor now exports discovered `DOFUS_CHROME`, mitigating common distro name differences. Any deeper Chromium sandbox/display issues belong to capture driver/runtime, not supervise.sh.
- `capture/run.py` requires `client/www/build/script.js` and project layout; not owned.

### 2) `scripts/apply-zram.sh` - Android guest script, not Linux host runtime

**Evidence**
- Shebang: `#!/system/bin/sh` (`file` reports "a /system/bin/sh script"). Header/comments explicitly state it is pushed via adb and run inside Android guest: `adb push ... /data/local/tmp/ && adb shell sh /data/local/tmp/apply-zram.sh`.
- Git mode was 100644 (non-executable).

**Fix applied**
- Restored executable working-tree bit (`chmod +x`) as a harmless permission fix. No shebang/content change; changing to a Linux shebang would break intended Android guest use.

**Residual / out-of-scope**
- `/data/local/tmp` references in comments are Android paths, not Linux `/tmp` hardcoding issues. Script should not be treated as a Linux host distro script.

### 3) `tools/install-linux-handler.sh` - missing curl dependency warning

**Evidence**
- Desktop handler Exec uses `curl -sG --data-urlencode ... http://127.0.0.1:${WEB_PORT}/__oauth_callback`; script previously checked only `xdg-mime`/`update-desktop-database`, not `curl`. Missing curl causes silent handler failure.

**Fix applied**
- Added install-time warning when `curl` is not found.

**Residual / out-of-scope**
- Handler still depends on user-session desktop integration (`xdg-mime`, desktop DB update) and local web server on configured port.

## Owned-scope summary

| File | Issue | Status |
|------|-------|--------|
| `capture/supervise.sh` | `/tmp/opencode` lock dir not created; log dir not ensured; hardcoded absolute path comment; no python3/node/chromium dep checks/discovery | Fixed |
| `scripts/apply-zram.sh` | Non-executable mode; Android shebang is intentional (not Linux host script) | Mode fixed; shebang documented |
| `tools/install-linux-handler.sh` | No curl dependency warning | Fixed |
| `desktop/*.sh` | None present | N/A |
| `tools/*.sh` (other) | Only `install-linux-handler.sh` present | N/A |
| `scripts/*.sh` (other) | Only `apply-zram.sh` present | N/A |
| `Makefile` | Not present | N/A |
| systemd units | None found | N/A |

## Validation

```sh
bash -n capture/supervise.sh scripts/apply-zram.sh tools/install-linux-handler.sh  # ok
git diff --stat -- capture/supervise.sh scripts/apply-zram.sh tools/install-linux-handler.sh
# capture/supervise.sh           | 39 ++++++++++++++++++++++++++++++++++++---
# tools/install-linux-handler.sh |  4 ++++
# 2 files changed, 40 insertions(+), 3 deletions(-)
# scripts/apply-zram.sh: working-tree executable bit restored; HEAD already 100755
```
