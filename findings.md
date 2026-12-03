# Dupe Candidate Test Findings (T1–T6)

**Scope:** repo's LOCAL emulator only. No traffic to production Ankama hosts
(Kelerog / Tiliwan / Oshimo). A PASS would mean PASS (emulator), never
"confirmed on Ankama".

**Result: no tests are scored.** Two truths:

1. As shipped, there was **no local Dofus-protocol emulator**; the only live
   peer was production. STEP 0b failed at the root. See `coverage.md`. (Since then
   `server/` provides a loopback Primus scaffold; see 2.)
2. A minimal local-only scaffold has now been built in `server/` (loopback,
   verifiable `/__identity`, policy-switchable `commit`, SQLite, M0 HAAPI
   stub). **M1c+M2 now implemented on a real Primus server (`server/src/m1.mjs`)
   and verified against my OWN `primus-client`, NOT an unmodified game client;
   no gate is passed.** Raw-Primus + crypto blockers removed; `login` NOT
   encrypted; order/names corrected from `client/beautified`; `HelloGame`,
   `ProtocolRequired`, `CharacterSelectedForce`, `CharactersList`,
   `IdentificationSuccessWithLoginToken`, `SelectedServerRefused`,
   `AuthenticationTicketRefused`, `ConnectionFailed` present; `KamasUpdateMessage`
   =`kamasTotal`+`gameMode`; `ProtocolRequired` not emitted (only logged; 1.75
   number unknown). **M1a-1 (unmodified 1.75 client + real `login`
   synthetic=false) + M1c/M2 (unmodified client 60s/5min zero-drop) NOT
   verified; `wire/real/` empty; `wire/fixtures` synthetic.** M4 not implemented.
   (Bolgrot seed is Dofus 2.X protocol 1594 + netcoreapp3.1, not a 1.75 base;
   only .NET Core 10 runtime + new `primus`/`primus-client`.)

Under the verdict taxonomy every test remains **UNSUPPORTED**, not FAIL, not
PASS. See `matrix.md`. What IS verified is the persistence policy core (M3)
and M0 identity — not any T1–T6 path.

## Verdict table

| Test | Variants tried | Observed | Verdict | reload-survived | Confidence |
|------|----------------|----------|---------|-----------------|------------|
| T1 exchange desync | none — no server target | No local exchange server; peer is production. Recorded production `Exchange*` transcript in `decoded/exchange.jsonl`. | UNSUPPORTED | n/a | High |
| T2 HDV expiry refund | none — no server target | No local bid-house store/expiry scheduler. `decoded/hdv_bid.jsonl`. | UNSUPPORTED | n/a | High |
| T3 achievement re-claim | none — no server target | No local achievement state. `decoded/achievement.jsonl`. | UNSUPPORTED | n/a | High |
| T4 NPC sell / rounding | none — no server target | No local NPC shop. `decoded/npc_shop.jsonl`. | UNSUPPORTED | n/a | High |
| T5 shop / goultine | none — no server target | No local IAP path; IAP is third-party. | UNSUPPORTED | n/a | High |
| T6 fight-state desync | none — no server target | No local turn sequencer. `decoded/fight.jsonl`. | UNSUPPORTED | n/a | High |

## Harness validation (STEP 0 + STEP 1, measured on this host)

- Bridge `POST http://127.0.0.1:8893/directive`, Bearer secret
  `~/.local/share/DofusFarm/local_secret`. Envelope keys:
  `id, ts, directive, tool, args, source, target_instance`. Response:
  `{ok, id, target, result:{ok,data,error,at}, snapshot}`.
- This host is **WebKitGTK 4.1 / Photino**, **not** Chromium, **no CDP** on
  9222. The old CDP `harness.js` did not apply; it has been replaced with a
  bridge-based version.
- **(a) evaluate / read a value:** PASS. `debug.inspect{path,depth}` returns
  bounded values; `debug.version` → `{build:"2026-11-17b"}`.
- **(b) subscribe to a bus event:** PASS. In-page `cm.emit` is wrapped
  (`__agentInWrapped=true`) and appends to `window.__agentIncomingRing`;
  `sendMessage` is wrapped (`__agentOutWrapped=true`) → `__agentOutgoingRing`;
  `__agentBattleRing` captures fight events. `node harness.js watch` tails them.
- **(c) call sendMessage with a real message:** capability **added**, not yet
  exercised end-to-end (no emulator). New in-page directive `debug.raw_send`
  (`name`, `payload`, `confirm===name`) calls `_cmSend`/`connectionManager.sendMessage`,
  triple-gated: `__agentAllowRawSend===true` + `confirm===name` + `HARNESS_ALLOW_RAW_SEND=1`,
  and `harness.js armSend` refuses to arm unless `debug.connection_info` proves a
  verifiable local/private emulator peer (never production/unknown). Not fired here.
- **ping → pong:** could not be validated by *sending* `BasicPingMessage` (would
  emit to production; no emulator). The harness can *see* `BasicPingMessage` /
  `BasicPongMessage` inbound and flags `ping_seen`/`pong_seen`; recorded
  production logs contain `BasicPingMessage`→`BasicPongMessage`
  (see `dofus-network/trajectories/`). `node harness.js selftest` →
  `verdict: BRIDGE-OK`, `raw_send_armed: false`, `peer_looks_like_production: null`.
- **snapshot + reload-truth:** `snapshot()` reads `gui.playerData.inventory`,
  kamas, bank, HDV, achievements, battle tail; `verify-reload` calls
  `debug.reload`, re-reads after `connected && in_world`, and exposes only
  `post_reload_truth`. Implemented; requires an emulator to exercise.
- `node harness.js selftest` output: `read_evaluate_ok=true`,
  `subscribe_bus_ok=true`, `incoming_hook=true`, `outgoing_hook=true`.

## What changed vs. earlier findings.md

- Removed the earlier "CloudFront WAF datacenter IP block" claim. Measured
  truth: guest login works on this Linux host (`reached the world id:4404438`),
  `in_world=true`, peer `54.81.172.35:443` cert `CN=*.ankama-games.com`
  (Ankama production). There is no datacenter-IP block here.
- `recon.md` previously claimed host type (A) Chromium-CDP. Corrected addendum:
  current host is WebKitGTK/Photino, no CDP. The agent bridge is the real
  channel.
- T1–T6 are UNSUPPORTED due to missing emulator, not BLOCKED by WAF.

## Real data produced instead of fabricated emulator runs

`decoded/` holds timestamped send/recv transcripts per topic extracted from
recorded production sessions (`tools/extract_decoded.py`, source
`dofus-network/trajectories/play_*.jsonl`). These prove message names/formats;
they do not prove server-side ordering and are not used as evidence of a dupe.
