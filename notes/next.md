# next.md — ranked next steps

## Why nothing scored

STEP 0b failed: this repo has no Dofus-protocol server emulator. The only live
peer is production Ankama, which is out of scope. T1–T6 are UNSUPPORTED, not
FAIL. Full evidence in `coverage.md`. No production testing was performed.

## Ranked next steps

1. **Finish the local server (gates first; nothing scored yet).** A loopback
   scaffold now exists in `server/` (Node 26 `node:sqlite`, no deps):
   verifiable `GET /__identity`, `POST /__policy`, `GET /__dump`, SQLite
   `entity`+`applied_msg`, single `commit(entity,fn,policy,msgid)`,
   `NAIVE`/`ORDERED`/`MUTEX`, self-signed `CN=localhost` + local CA
   (`server/tls/gen-cert.sh`), minimal accept-anything HAAPI stub. **M3 proven**
   (`node server/smoke.mjs` SMOKE-OK); **M0 partial** (`harness.js
   assert-identity` ok). `msgids.json` rewritten authoritative (843,
   **wire-name ids, NO numeric ids**, sha256 `bba04558…`). NOT done: M1/M2
   wire-compatible 1.75 handshake + map (real client → local session), raw
   `wire/` byte capture to verify Primus/Dofus framing, M4 paths, M5. Bolgrot
   seed is Dofus 2.X protocol 1594 + netcoreapp3.1, not a 1.75 base;
   only .NET Core 3.1 runtime + new `primus`/`primus-client` runtime; treat as
   scaffolding only. Order: M0→M1→M2→M3→M4→M5, report each gate.
   `DOFUS_LOGIN_HOST` / `network.ini login_host=` → `127.0.0.1`. TLS: trust
   `server/tls/ca.crt` in WebKitGTK or use app TLS bypass + record which.
   `harness.js` needs updated `scripts/mobile-disguise.js` loaded + reload so
   `debug.raw_send`/`debug.allow_raw_send`/`debug.connection_info` exist.
2. **Rebuild + reload on the emulator.** `dotnet build
   desktop/DofusFarm.Desktop.csproj -c Release`, start the local server, start
   the client, `node harness.js selftest`, then validate send with one harmless
   `BasicPingMessage` → expect `BasicPongMessage`. Only then run T1–T6 in order.
3. **Wire armed-send safely.** On the emulator only:
   `HARNESS_ALLOW_RAW_SEND=1 node harness.js allow-send --allow`, then
   `node harness.js send <Name> '<json>' --yes`. `armSend` independently re-checks
   that `debug.connection_info` proves a verifiable local/private emulator peer and
   refuses production. Keep `confirm===name`. ≤5 msg/sec unless a test needs a
   burst; stop on rate-limit/kick.
4. **Persistence truth.** On the emulator, read the world store directly
   (SQLite/Postgres/in-memory dump) before/after; else reconnect and compare.
   A dupe that vanishes on reconnect is a client illusion — record it.
5. **Use `decoded/` as the baseline.** Compare emulator runs against the
   recorded production `send`/`recv` ordering in `decoded/<topic>.jsonl` to
   isolate ordering differences (relevant to T1/T6).
6. **Optional read-only production confirmation — only if explicitly
   authorized.** Only after steps 1–4 are green, and only read-only. Do NOT
   send `ExchangeAccept`/`ExchangeLeave`/`AchievementRewardRequestMessage`/etc.
   to a production account. Duping on a live service is unauthorized and real
   economic fraud; not a valid research step here.
7. **T5 caveat.** Shop/goultine IAP involves a third-party receipt validator.
   If the emulator stubs it, score UNSUPPORTED and say so; do not simulate a
   receipt validator.

## Harness hygiene notes

- This host has no Chromium/CDP. Use the `8893` bridge; `dofus-net-proxy:8880`
  is a relay, not a frame logger. `proto/decode.py` needs a `wire/` capture
  that this host does not produce; `tools/extract_decoded.py` decodes the
  existing PLAY_LOG trajectories instead.
- `msgids.json` is not required for send/recv on this build; messages are named.
- Confirm the in-page handlers load: check `dofus.connectionManager.__agentInWrapped`
  / `__agentOutWrapped` and that `window.__agentDirective('debug.raw_send',…)`
  returns "raw send disabled" (not "no client handler") before trusting the gate.

## Promising but untested

- The `__agentBattleRing` already reconstructs fight ordering for T6; verify
  against an emulator sequencer.
- `SequenceNumberRequest`/`SequenceNumber` gaps in `decoded/fight.jsonl` as a T6
  signal template.
- `ExchangeLeave`/`ExchangeAccept` ordering in `decoded/exchange.jsonl` (only
  production HDV-buy `Exchange*` were recorded, not player-to-player trade).