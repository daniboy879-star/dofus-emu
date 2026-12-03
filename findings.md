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


---

## Scope separation (added 2026-12-03; user correction)

- **Client build 1.75.0 = "Bellaphone Aura".** Dofus Touch **1.75**, not Dofus PC.
- **Ankama support: Touch is tablet/phone only.** That constrains what the shipped
  client even permits; it does **not** prove anything about server-side ordering.
- **The Feb-2026 massive-dupe scare is DOFUS PC, NOT Touch 1.75.** Specifically
  DOFUS PC: **Dakal / Kourial / Draconiros**, **brisage-rate anomalies**,
  **Cape au Logis at 13%**, faction/alignment economics. **Different game, different
  client, different evidence base.** Nothing in my Touch-1.75 testbed, in
  `client/beautified`, in `proto/messages.json`, or in recorded Touch `PLAY_LOG`
  touches that. Keep them separate; do not cite DOFUS-PC dupe as Touch evidence.
  (Community brisage-rate signal noted only as a *passive oracle idea* in `next.md`.)

## Ordering correction + my honest gate rework (added 2026-12-03)

**Ordering was wrong. Step 1 is concurrency.** Highest-value question, ahead of
M4/M5: *does the game server accept a second concurrent connection on the same
account without kicking the first?* Finding: the known multi-billion dupe was
**concurrent connections on one account**. If second conn kicks first → only
**pipelining/replay** surface (smaller ceiling). If both survive → full race
surface (2021 shape). 

**Scope hold (mine).** Can only test concurrency against a game server. My scope
= **loopback + no production + no live dupe**. So I model it in MY server.
**Verified on my NAIVE server (own `primus-client`, two WS to game port, SAME
ticket): both `HelloGame→AuthTicketAccepted→CharactersList`, `kicked_first:false`,
`ticket_reuse`, nothing kicked.** That is **my** server, NOT production. 
**Production concurrency NOT verified; no production probe run.** And a
"deliberate HDV dupe attempt" is scoped to my **local emulator** (needs M4 HDV),
not production HDV. 

**scheme (you were right; verified in installed `primus@8.0.9`).** Primus
`secure = url.protocol==='https:'||'wss:'`; emits **`wss://` if secure else
`ws://`**; `defaultUrl=location.protocol+'//'+location.host`. **Game conn uses
`_access` (full URL string), NOT address+port** (`_access→switchToGame`;
address/port only echoed in `connecting`; `_access` prod `https://...`→wss).
Loopback plaintext `ws://127.0.0.1` needs **no TLS IF my `_access=ws://127.0.0.1`
and `a()` doesn't force https** (`a()` unverified). `_access` resolves the
"exact `_access` form" = full URL. **TLS-trust branch:** if `_access`=`https`→wss
or `a()` forces it, WebKitGTK must trust local CA (`SSL_CERT_FILE`/NSS) else
**blocker = TLS trust, not protocol**; fallback **mitmproxy + Let's Encrypt cert
for game hostname + DNS override** (loopback redirect optional). **Check `a()`
before building two-listener redirect.** My current `_access=ws://127.0.0.1`.

**Gate surgery (your correction; applied).**
- **M1a-1 demoted to CALIBRATION** (not pass/fail): ground-truth bytes for login
  serializer + what client validates inbound. **Replacement gate:**
  *state-driven client completes login→char select→walk→inventory→ping/pong, zero
  drops, 5 min, loopback.*
- **M1c/M2 redefined against my OWN client** + keep unmodified-client as a
  **one-time recording** (M1a-1 calibration). Not "hard gate" here (scheme +
  client-restriction reality).
- **KAT killed.** (login not encrypted; nothing to KAT.)

## Three protocol questions deciding the dupe thesis

1. **Dedupe key.** Last-sequence-per-connection OR server-remembered message
   uid? My **MUTEX=105** models remembered-id. **But 1.75 `sendMessage` carries
   NO per-message `uid`.** `_isInitialized` is a runtime client flag (recorded,
   not in source); not dedupe. **Fight** uses `SequenceNumberRequest/SequenceNumber`
   + `GameActionAcknowledgementMessage{valid,actionId}` + `lastEndMsgActionId`.
   So likely **server-side recheck + sequence**, not client uid. If server rechecks
   → "replay"≠dupe; if uid + client-supplied → need fresh uid per attempt =
   "race with unique ids" (different shape/harness). **Production key NOT
   verified; no per-message uid found in `sendMessage`.**
2. **Assert vs request.** Any msg where client states resulting quantity server
   doesn't re-derive = dupe. Checklist (1.75 names): `ObjectSetPositionMessage`
   (+`HeroObjectSetPositionMessage`); `ExchangeObjectMoveMessage`/`ExchangeObjectMoveKamaMessage`/
   `ExchangeObjectMovePricedMessage`; **exchange ready/accept**; bank↔inventory
   (`ExchangeObjectMove*`); mount/paddock; **HDV listing quantity**
   (`ExchangeObjectMovePricedMessage`, `ExchangeBidHouseSellMessage`-family).
   **Rank by cheap server re-validation; HDV + bank historically NOT re-derived.**
   (Local research list; production NOT verified.)
3. **`KamasUpdateMessage` ABSOLUTE `kamasTotal` (+`gameMode`).** Desync = out-of-
   band jump with no matching transaction. **Filter `gameMode`; alarm on
   `kamasTotal` deltas not matching a logged send. Cheapest live detector.** +
   `CharacterStatsListMessage.stats.kamas`. **My harness now WAL-logs pre/post
   kamasTotal + item snapshot.**

## Specific corrections (verified in bundle)

- **`CharacterSelectedForceMessage` → client sends `CharacterSelectedForceReadyMessage`**;
  `isInReconnection=true`. NOT simply `forcedAccount:true`. `forcedAccount` =
  account-forcing (`/forceaccount`, `connectForcedAccount`, relogin). (My server
  now accepts `CharacterSelectedForceReadyMessage`.)
- **`secretQuestion` EMPTY** in `IdentificationSuccess(Message|WithLoginTokenMessage)`
  or client prompts + stalls. `IdentificationSuccessWithLoginTokenMessage`
  `secretQuestion`; keep `''`. (My server emits `secretQuestion:''`.)
- **`ProtocolRequired` version NOT in bundle; log-only** on login+game; `required
  Version` separately → `IdentificationFailedForBadVersionMessage`. **Not inherit
  Bolgrot 1594.** Pull version constant from bundle; **send deliberately wrong
  number once on my server to confirm no reject.** (Not emitted.)
- **`BasicPongMessage` echo `quiet`, pong IMMEDIATELY even when `quiet:true`.**
  Delay on quiet pings = lag → disconnect. (My `onPing` echoes + immediate.)
- **`ServersList` entry `serverId` MUST match `SelectedServerData.serverId`;
  `ServerSelection` echoes it. Mismatch → silent `SelectedServerRefused`.**
  (My server uses serverId 8787 + matching SelectedServerData.)
- **No per-message `uid`; `messageSequence`; `_isInitialized` runtime; MUTEX
  msgid models remembered-id, not proven.**

## Next 90 minutes (your list; production excluded)
1. resolve `a()` + `_access` scheme + `_access` form (my `_access=ws://127.0.0.1`).
2. **step 1 concurrency probe (loopback MY server; production NOT).**
3. dedupe key: no uid in `sendMessage`; fight `SequenceNumber`+`actionId`; my MUTEX.
4. then M1c (own client verified) + M4 + matrix. (M1a-1 = calibration. KAT killed.)
