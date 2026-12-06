# DofusFarm

## 1. What it is
- Five components: Host (WinForms), Client (WebView2/Cordova under dofus.local), Relay (Go proxy :8880+n), Brain (Python agent), Sentinel (telemetry on 127.0.0.1:8890)
- Client not an emulator: Cordova bundle served over local origin, Edge renders it, shim makes it look like Android phone

## 2. Quick start

### Windows installer

With Git and Git LFS installed, open PowerShell and run:

```powershell
git lfs install
git clone https://github.com/saoxdxd2/dofus-emu.git
cd dofus-emu
git lfs pull
& ".\windows setup.exe"
```

The installer targets Windows x64; Windows 11 x64 is the tested installation platform. Allow the Windows administrator prompt and keep an internet connection available for WebView2 and Python dependency downloads. No .NET SDK, Go, Node or system Python installation is needed to run the prebuilt installer.

The executable is stored with Git LFS. If an existing clone contains only a small text pointer instead of the installer, run `git lfs pull` in that clone before opening it.

The initial installer uses source revision `f383f5d` plus the accompanying Windows build and packaging fixes. The EXE is a prebuilt snapshot. Updating the source checkout does not rebuild it; a new installer must be built and committed to include later source changes. Configure your own accounts and network settings after installation.

### Build and run from source
- Build: `compile.bat` (Go relay + DofusFarm.exe + uninstall.exe + setup.exe); `--include-legacy-emulator` adds Android path
- Run: `DofusFarm.exe`, Settings → Network → Auto, Test for healthy candidate
- Instances: slot n → relay port base_port(8880)+n, profile dir %LOCALAPPDATA%\DofusFarm\webview2_profiles\<instance>
- Grid: 9 columns (Status, INSTANCE NAME, SLOT, HOST MEMORY, HOST CPU, DEVICE PROFILE, NETWORK, ACTION, AI); port not displayed as column but stored in InstanceModel.Port
- Shortcuts: F5 start, F6 stop, F7 order, F12 emergency, F8 dry run (virtual keys in ai_settings.ini); editor refuses duplicates
- AI indicator: nav-strip pill, 4 shapes: running/step N/hdv.list advanced (model), idle, stopped/last step N, waiting for first step; aggregates N running across slots

## 3. Architecture
- Host ↔ WebView2 client, one relay per instance on 8880+n
- ProxySupervisor (C#): auto probe exit IP + latency, reject own-IP, rank local tunnel first then lowest latency, re-test every 45s, fail-over on switch (rebuilds relays on same ports)
- Modes: auto (default), wireproxy (bin\warp\wireproxy.exe → SOCKS5, no Windows routing), warp (system WARP via warp-cli, takes over all routing), custom (upstream= or proxies.txt round-robin), direct (IP exposed)
- Measured: TCP proxy works; WARP blocked on this host; supervisor re-probes and switches same day

## 4. Relay
- Go binary: HTTP CONNECT proxy with CONNECT support, asset cache in asset_cache/ (hard-linked mirror at files/<host>/<path>, negative cache for 403/404, neighbour-map prefetch, graph crawler, mods rules.json)
- Fail-closed: dials refused with error when upstream dead, not retried direct; -allow-direct is opt-out and logs every fire
- Modes table: auto/wireproxy/warp/custom/direct — Windows routing? auto=no, wireproxy=no, warp=yes, custom=no, direct=no

## 5. AI stack
- Budgets: ~150 MB RAM, decision within game-tick latency
- Encoder: 24.9M params, INT8 25.4 MB shipped, ~62 ms/decision, bit-identical fp32 on gate; default policy=rule (QuestPlanner); --policy encoder loads 24.9M model, --policy planner loads models/tool_policy.onnx (42→21 logits, 49K params, val acc 0.8599)
- Planner: AND/OR search over game DB, kamas/min pivot = best (dropped×rate×kills/min) × farming vs buying; level-1→level-200 item: buy in 369 min farming Boufton Pâlichon at 113/min
- Knowledge base: 32.6 MB on disk (data/kb/dofus_kb.npz 250KB + dofus_names.bin 2.7M = 2.95M); 5.3 MB in RAM via compact typed arrays + 1 name blob (23× less than json.load); verified via data/kb/dofus_kb.npz and data/kb/dofus_names.bin
- 31 tools (capabilities.json): knowledge.search/local, nav.goto/directive, nav.follow/directive, quest.list/local, quest.advance/directive, farm.start/directive, farm.stop/directive, fight.join/directive, fight.pass/directive, inv.list/directive, inv.sell/directive, inv.equip/directive, hdv.scan/directive, hdv.list/directive, hdv.buy/directive, hdv.prices/directive, chat.say/directive, state.snapshot/directive, safe.stop/directive, knowledge.remember/local, knowledge.forget/local, fight.state/directive, fight.plan/local, fight.estimate/local, tap.interactive/directive, ui.tap/directive, ui.icons/directive, shop.buy/directive, ui.close_window/directive, ui.accept_window/directive, ui.press_escape/directive
- Agent loop: observe→choose→guard→execute→settle→verify→decide; settle re-observes after world-changing tool; no wall-clock budget (steps=0=unlimited); stops when goals met, progress stalls, or stopped; every step logged to autopilot.jsonl with observation/call/latency/label

## 6. Network layer
- Three layers: relay (Go, CONNECT+CONTROL), supervisor (C#, probe+rank+failover), modes (auto/wireproxy/warp/custom/direct)
- Relay rewrites dofus.local:443 → dt-proxy-production-login.ankama-games.com:443
- Egress: socks5:// (local resolution, Cloudflare SOCKS cannot resolve Ankama by name), http:// CONNECT (optional creds), fail-closed
- Fail-closed: no retry direct; -allow-direct opt-out logs every fire
- Cache: asset_cache/ with .meta sidecar, hard-linked mirror at files/<host>/<path>, negative cache for 403/404, neighbour-map prefetch, graph crawler, mods rules.json for CDN rewrite
- Supervisor candidates: userspace tunnel, configured upstream, proxies.txt entries; probe real exit IP + latency; reject candidate whose exit IP equals this machine's own; rank: local tunnel first, then lowest latency; re-test every 45s; fail-over rebuilds relays on same ports
- Directives: POST http://127.0.0.1:8893/directive (live port from bridge_port.txt, defaults to 8893); envelope: {id, ts, directive, tool, args, source, target_instance}; response: {ok, id, target, result:{ok,data,error,at}, snapshot}

## 7. Client bundle updates

The desktop and Linux web updaters read the release's `manifest.json`. Each asset has its own version token. A changed stylesheet, a newly listed image, or a missing file can trigger an update even when the JavaScript version stays the same. The Linux web updater checks each installed copy of `www`.

The updater downloads and validates changed files before replacing installed files. It writes `client_version.json` after installing the assets. If a download fails, retry the update. If a process stops during installation, restart the same updater so it can recover its transaction. The desktop's `no-client-update.flag` allows checks while pausing installation. Its `build/script.js.bak` stores the original script used for local recovery.

On Linux, the launcher's Python sync step archives the build script, stylesheet and release metadata. It updates the receipts for the two files it manages and preserves other installed assets. A stylesheet-only release gets its own archive. `python3 tools/sync_client_build.py --check-only` reports a pending sync with exit code 2. The build stamp records the source build and the per-file receipt records the installed asset versions.

## 8. Configuration reference
- network.ini: mode(=auto), socks_port(40000), upstream(empty=proxies.txt), base_port(8880), fail_closed(1), extra_args(empty), wireproxy_conf(empty), log_path(empty), exit_proxy(empty)
- Key mapping: base_port→-port, log_path→-log, fail_closed→absence of -allow-direct
- ai_settings.ini: mode, target_slot, policy(=planner), dry, steps(0=unlimited), goals, order, shortcut.<action> as virtual-key ints
- client-version.ini (optional): pins version without rebuild (app=3.15.0, code=3015000, build=1.75.2)
- Environment: DOFUS_FARM_HOME(alternate install root), DOFUS_EVIDENCE(root of out-of-repo evidence, default ~/dofus-evidence), DOFUS_BOARDS(fight_board file, default %LOCALAPPDATA%\DofusFarm\fight_boards.jsonl), ANDROID_SDK_ROOT/ANDROID_HOME(legacy only), LOCALAPPDATA(profiles, logs, autopilot labels)

## 9. Troubleshooting
- No healthy egress: Settings → Network → Test; read per-candidate reasons
- Instance won't start: fail-closed with no candidate; switch to custom + proxies.txt
- Tunnel listening but not passing traffic: ISP drops WARP UDP → use custom + live proxy, or system WARP (uses 443)
- WiFi died after enabling WARP: Settings → Repair my network (warp-cli disconnect, sc stop CloudflareWARP, flush DNS, probe ankama.com + 1.1.1.1:443), then stay on auto/wireproxy
- Black screen, no error: [UPDATER] lines; DofusFarm.exe --bundle-selftest
- Login fails right after client update: updater re-applies patches; verify [UPDATER] patched staged bundle
- Guest login 403: guest quota for your IP exhausted; use real account or wait
- SOCKET_LOST: malformed appVersion param; version param must be emitted last
- Relay port already in use: stale dofus-net-proxy.exe killed on launch
- Two hosts fighting: single-instance mutex Global\DofusFarmManager_SingleInstance_Mutex_2026
- AI loop exits immediately: check goals in %LOCALAPPDATA%\DofusFarm\ai_goals.txt AND both stop locations: %LOCALAPPDATA%\DofusFarm\AUTOPILOT_STOP[.<instance>] and REPO_ROOT\AUTOPILOT_STOP (CLI default)
- Every directive fails though UI looks normal: read %LOCALAPPDATA%\DofusFarm\bridge_port.txt (default 8893, measured 8896 on this machine); agent/bridge.py defaults to 8893, so hardcoded 8893 anywhere is a bug
- Pill says running but nothing moves: check for "AI running - waiting for the first step" and "[ai] attached to brain daemon" vs "fell back to per-instance children" in AI console

## 10. Tests and self-checks
- Bundle selftest: `DofusFarm.exe --bundle-selftest`, read bundle-selftest.txt
- AI status selftest: `DofusFarm.exe --ai-status-selftest`; outputs: idle form "AI stopped - last step 42", running form "AI running - step 42 - hdv.list advanced (model)", no log "AI idle", first step "AI running - waiting for the first step"
- Relay tests: `cd scripts && go test dofus-net-proxy.go dofus_net_proxy_bench_test.go dofus_net_proxy_equiv_test.go dofus_net_proxy_relay_test.go`
- Agent offline (no game, no network, no torch): `cd dofus-network && python -m agent.regression && python -m advisor selftest`
- Old gate removed 2026-10-25: `agent.smoke_verifier`, `agent.selftest`, `networkhealth.selftest` no longer exist; replaced by `agent.regression` (loop/verifier contract + 31-tool vocabulary + combat/data suites + C# host compile + Kaggle mirror drift) and `advisor selftest` (91 checks)

## 11. Known limits
- One account per slot; host claims accounts so two instances cannot use same login
- Guest accounts die on update (server-side); update wipes them
- Pool is public proxies: slow, shared, die often; Scan proxies.txt prunes them; nothing makes a free proxy reliable
- Verifier head not yet a learned improvement: GUI auto-loads verifier_head.onnx but 1.0 accuracy is circular (rule labels on rule features); read-only tools never model-labelled; see KNOWN_GAPS G6
- Drift prints REPLAN; one line of wiring needs a live plan to mean anything
- Two models measured at 95.3 MB; 137 MB design budget holds only on this machine with these artifacts
- Legacy Android path unmaintained and excluded from default build; --include-legacy-emulator puts it back; engine selector removed from UI

## 12. Documentation index (redirect)
- Consolidated into this README.md; all other .md files merged or scheduled for deletion
