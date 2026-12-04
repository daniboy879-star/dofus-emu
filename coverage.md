# coverage.md — STEP 0b emulator message-coverage audit

**Verdict: this repository now has a loopback Primus scaffold in `server/`**
(verified `node server/smoke.mjs` SMOKE-OK on 2026-12-03). M3 policy core proven.
M0 `/__identity` harness assertion verified. M1/M2 not yet wire-compatible.
T1–T6 remain UNSUPPORTED for production client → local session, but the server
scaffold is a working foundation.

Audit date: 2026-12-03. Repo: `/home/sao/Documents/dofus-emu`.

The coverage gate cannot be fully satisfied without a Dofus-protocol server
emulator (or a private server you control); the harness in `harness.js` is built
to target one, not production. Local evidence: `server/` provides `/__identity`,
`/__policy`, `/__dump`, SQLite `entity`+`applied_msg`, `NAIVE`/`ORDERED`/`MUTEX`,
self-signed `CN=localhost` + local CA. `msgids.json` has 843 wire-name ids,
sha256 `bba04558…`.

## Per-message coverage (server side)

| Message | Inbound server handler | Outbound server emitter | Test |
|---|---|---|---|
| `ExchangeObjectMoveMessage` | absent (no server) | absent | T1 |
| `ExchangeObjectMoveKamaMessage` | absent | absent | T1 |
| `ExchangeAcceptMessage` | absent | absent | T1 |
| `ExchangeLeaveMessage` | absent | absent | T1 |
| `ExchangeStartedBidBuyerMessage` | absent | absent | T2 |
| `ObjectAveragePricesMessage` | absent | absent | T2 |
| `AchievementFinishedMessage` | absent | absent | T3 |
| `AchievementRewardSuccessMessage` | absent | absent | T3 |
| `ObjectAddedMessage` | absent | absent | T1/T4 |
| `ObjectDeletedMessage` | absent | absent | T1/T4 |
| `KamasUpdateMessage` | absent | absent | T1/T4 |
| `shopOpen` / `shopIAPArticles` | absent | absent | T5 |
| `moneyGoultinesAmount` | absent | absent | T5 |
| `SequenceStart`/`SequenceEnd`/`SequenceNumberRequest` | absent | absent | T6 |

"Absent" = no server implementation exists to handle it in this repo. To run
T1–T6 as specified you must supply a Dofus-protocol server emulator.

## What the repo does provide

- A working in-page bridge to the **live client** (`8893`): read state,
  `sendMessage` capability, outgoing/incoming rings
  (`__agentOutgoingRing`, `__agentIncomingRing`, `__agentBattleRing`).
- Recorded **production** message transcripts in
  `dofus-network/trajectories/play_*.jsonl`, decoded into `decoded/` by
  `tools/extract_decoded.py`.
- A message schema in `proto/messages.json`.
- **Loopback Primus scaffold in `server/`** — M0 identity, M3 policy core,
  SQLite persistence, verified `node server/smoke.mjs` SMOKE-OK.
- `node server/smoke.mjs` SMOKE-OK proves NAIVE/ORDERED/MUTEX idempotency
  on `POST /__commit`.

---

## 1. What the audit searched for

A server-side inbound handler table — a `switch`/dispatch that *receives* Dofus
protocol messages and mutates world state — covering at least:

`ExchangeObjectMove`, `ExchangeObjectMoveKama`, `ExchangeAccept`,
`ExchangeLeave`, `ExchangeStartedBidBuyer`, `ObjectAveragePrices`,
`AchievementFinished`, `AchievementRewardSuccess`, `ObjectAdded`,
`ObjectDeleted`, `KamasUpdate`, `shopOpen`, `shopIAPArticles`,
`moneyGoultinesAmount`.

Search ran across `*.go`, `*.cs`, `*.py`, `*.ts`, `*.js`, `*.rs`, `*.java`,
excluding the client bundle, `node_modules`, `bin/`, `obj/`, `publish/`,
`dist/` and `archive/`.

## 2. What actually exists (measured)

| Repo asset | What it really is | Server? |
|---|---|---|
| `desktop/EmulatorBackend.cs` | Android **device** emulator launcher (`adb`, `qemu-system-x86_64`). Runs the **real client**; the client then connects to Ankama. | No |
| `desktop/FarmEngine.cs` | Android SDK emulator orchestration (`SdkRoot/emulator/emulator`). | No |
| `dofus-network/` | Client-side telemetry / advisor / automation agent (Python). Consumes recorded sessions; does not answer protocol. | No |
| `scripts/cmd/dofus-net-proxy` | TCP/TLS relay proxy (`127.0.0.1:8880`). Forwards bytes; does not parse or answer Dofus messages. | No |
| `tools/linux-web-server.js` | Static file server for the client bundle (`127.0.0.1:8765`). | No |
| `desktop/agentbridge.cs` | Loopback HTTP bridge to in-page JS (`127.0.0.1:8893`). Dispatches `window.__agentDirective`. | No |
| `auth/`, `proto/`, `recon/` | HAAPI auth helpers, message schema `proto/messages.json`, recon dumps. Read-only assets. | No |
| `client/`, `archive/` | The shipped Dofus Touch client bundle. Client side only. | No |

Every hit for `ExchangeObjectMove`, `ExchangeAccept`, `AchievementFinished`, etc.
outside the client bundle is the **client's own** receive/parse code
(`client/beautified/script.js`, `client/archives/*/script.js`,
`archive/script-js/script.js`) or a Python test that reads recorded logs. No
process implements the server half.

## 3. Runtime evidence: the running client is on production

- Local listeners: `8880` (relay), `8765` (static), `8893` (bridge). **No**
  `443`/`5555`/`7777`/`8080`/`8888` game or login listener.
- `WebKitNetworkProcess` (pid 1334900) holds
  `ESTAB 192.168.1.22:42852 → 54.81.172.35:443`.
- `openssl s_client` to `54.81.172.35:443` returns
  `subject=CN=*.ankama-games.com`, `issuer=Amazon RSA 2048 M01`.
- `desktop/netsettings.cs:128`: `LoginHost = "dt-proxy-production-login.ankama-games.com"`.
- Bridge snapshot: `in_world=true`, character `Myai` id `4404438`, `connected=true`.

So the only live protocol peer is **Ankama production**, not a local emulator.

## 4. Per-message coverage (server side)

| Message | Inbound server handler | Outbound server emitter | Test |
|---|---|---|---|
| `ExchangeObjectMoveMessage` | absent (no server) | absent | T1 |
| `ExchangeObjectMoveKamaMessage` | absent | absent | T1 |
| `ExchangeAcceptMessage` | absent | absent | T1 |
| `ExchangeLeaveMessage` | absent | absent | T1 |
| `ExchangeStartedBidBuyerMessage` | absent | absent | T2 |
| `ObjectAveragePricesMessage` | absent | absent | T2 |
| `AchievementFinishedMessage` | absent | absent | T3 |
| `AchievementRewardSuccessMessage` | absent | absent | T3 |
| `ObjectAddedMessage` | absent | absent | T1/T4 |
| `ObjectDeletedMessage` | absent | absent | T1/T4 |
| `KamasUpdateMessage` | absent | absent | T1/T4 |
| `shopOpen` / `shopIAPArticles` | absent | absent | T5 |
| `moneyGoultinesAmount` | absent | absent | T5 |
| `SequenceStart`/`SequenceEnd`/`SequenceNumberRequest` | absent | absent | T6 |

"absent" = no server implementation exists to handle it. This is not a partial
emulator; it is zero server.

## 5. Global gate result

| Test | Coverage verdict | Why |
|---|---|---|
| T1 exchange desync | **UNSUPPORTED** | No server to desync; peer is production. |
| T2 HDV expiry refund | **UNSUPPORTED** | No server store, no expiry scheduler. |
| T3 achievement re-claim | **UNSUPPORTED** | No server achievement state. |
| T4 NPC sell / rounding | **UNSUPPORTED** | No server NPC shop. |
| T5 shop / goultine | **UNSUPPORTED** | No server IAP path (and IAP is third-party). |
| T6 fight-state desync | **UNSUPPORTED** | No server turn sequencer. |

## 6. What the repo *does* provide

- A working in-page bridge to the **live client** (`8893`): read state,
  `sendMessage` capability, outgoing/incoming rings
  (`__agentOutgoingRing`, `__agentIncomingRing`, `__agentBattleRing`).
- Recorded **production** message transcripts in
  `dofus-network/trajectories/play_*.jsonl`, decoded into `decoded/` by
  `tools/extract_decoded.py`.
- A message schema in `proto/messages.json`.

None of that substitutes for a server. To run T1–T6 as specified you must supply
a Dofus-protocol server emulator (or a private server you control); the harness
in `harness.js` is built to target one, not production.

---

## UPDATE 2026-12-03 (M1a/M1b re-examination; still UNSUPPORTED for T1–T6)

- **`wire_read.py` layout CONFIRMED** against `tools/test_export_wire.py` +
  generated `wire/fixtures/` (replayed read-only; sha verified; `unknown=0`):
  `kind(1=text|2=binary)+u32BE len+payload`, name inside payload `_messageType`/
  `data.type`, `messageSequence`, Primus `{"call":"sendMessage","data":{type,data}}`,
  `kind` byte previously read-but-discarded — patched `proto/wire_read.py`
  (`read_record`, kind↔index check, prints kind). See `proto/framing.md`.
  BUT the `wire/` format is **post-parse JS-boundary capture**, NOT raw bytes
  off TLS; raw WS under Primus is separate. `wire/` empty.
- **Capture pipeline pieces referenced but absent** — added read-only,
  UNVERIFIED `capture/inject.template.js` + `capture/collector.js`. **Not proven
  on this host**: no arbitrary eval, Primus instance module-scoped, Primus event
  names unconfirmed, can't reload+prove without a local server. **M1a gate not met.**
- **1.75 handshake ≠ requested order** (recorded + client + proto):
  `connecting`,`login`,`HelloConnectMessage`,**`IdentificationSuccessMessage`**,
  `ServersListMessage`,`ServerSelectionMessage`,`SelectedServerDataMessage`
  (2nd game conn 127.0.0.1),`AuthenticationTicketMessage`,
  `AuthenticationTicketAcceptedMessage`,`CharacterFirstSelectionMessage`/
  `CharacterSelectionMessage`,`CharacterSelectedSuccessMessage`.
  **No `ProtocolRequired`/`HelloGame`/`Identification`/`CredentialsAcknowledgement`/
  `CharacterSelectedForce`/`CharactersList`(not observed).** `BasicPing` client→
  server; `BasicPong` server→client. salt+key login crypto unverified.
  Full `proto/contract.md`. Only **emit registry names; unknown inbound dropped.**
- **M1b satisfied at `unverified` level:** `proto/contract.md`, `proto/framing.md`,
  `wire/fixtures/`, `msgids.json`. **Fixtures synthetic**, replayable, NOT real bytes.
- **M1c/M2 NOT implemented.** No gate passed. T1–T6 remain UNSUPPORTED.

---

## UPDATE 2026-12-03b — M1a deadlock attack; REAL contract recovered; M1a-1 still blocked

**Correction to my prior claims.** `client/beautified/script.js` (ground truth,
NOT the minified `build/script.js` + sparse PLAY_LOG I'd searched) proves:
- **`ProtocolRequired` PRESENT** on login AND game conns (`requiredVersion`,`currentVersion`; logged, not blocking). (Bolgrot `1594` not authoritative; 1.75 value observed at runtime.)
- **`HelloGameMessage` PRESENT** on game conn → `AuthenticationTicketMessage{ticket,lang}`. `AuthenticationTicketRefusedMessage`.
- **`IdentificationSuccessWithLoginTokenMessage` PRESENT** + listened; `ConnectionFailedMessage`; `SelectedServerRefusedMessage`.
- **`CharacterSelectedForceMessage`, `CharactersListMessage` PRESENT.** `IdentificationMessage`(client→server) ABSENT; `CredentialsAcknowledgementMessage` in proto but not `dofus.login`, not observed — NOT "absent from 1.75".
**Crypto RESOLVED:** `login`=`{username,token,forcedAccount,salt,key}` **NOT encrypted**; salt+key from `HelloConnectMessage` echoed PLAIN; token plain. crypto-browserify/AES+pbkdf2 shipped but NOT called for protocol; `a.decrypt(e,hm1,hm2)`=`ankamaCertification`, not login. **salt+key crypto premise FALSE; nothing to KAT on `login`.**
**Transport precise:** `connectionManager.sendMessage(n,d)`→`primus.write({call:'sendMessage',data:{type:n,data:d}})`; `send(c,d)`→`primus.write({call:c,data:d})`. `open`→`connecting`. `SelectedServerDataMessage._access`→`switchToGame`. **KamasUpdateMessage `kamasTotal`+`gameMode`.** `moneyGoultinesAmountSuccess/Request`,`GoultinesGivenMessage`.
**KamasUpdate + ordering + source locations** in `proto/contract.md`,`proto/framing.md`.

**M1a-1 demoted to CALIBRATION (not pass/fail); still no unmodified client + real `login`:** Primus lib `/build/primus.js` CDN-served not on disk; instance module-scoped; no arbitrary eval; can't read `.toString()`; no raw capture installed + can't reload+prove; **Primus raw WS framing unrecoverable offline.** `kind+u32BE+len+payload`=app `wire/` capture not raw Primus WS. **Real `login` capture (synthetic=false) NOT produced.** Built `server/src/stub.mjs` (HelloConnect-only, loopback, emits kind+u32BE+len+JSON, holds, logs raw, captures `wire/real/`, UNVERIFIED against real Primus) — mechanism real, can't elicit from real client here. No production.
**M1a-2 DONE:** `synthetic`+`source` provenance; real→`wire/real/`, synthetic→`wire/fixtures/`; `wire_read --require-real` (exit 3 when no synthetic=false); `--synthetic any|only|exclude`. `wire/real/` empty.
**M1a-3 DONE (offline disk extraction):** cipher chain, inbound handling, `KamasUpdate`, `login`, source locations; `proto/framing.md`,`proto/contract.md`.
**M1a-4 (KAT) KILLED:** login not encrypted; no protocol crypto; nothing to KAT; replay-real-`login` impossible (no real capture). Not faked.
**M1c/M2 NOT implemented.** T1–T6 UNSUPPORTED. No production.

---

## UPDATE 2026-12-03c — raw-Primus + crypto blockers REMOVED; M1c+M2 implemented (own-client verified)

- **New deps (flagged): `primus@8.0.9`, `primus-client` (server/node_modules).** Real Primus **server** handles raw WS framing; no need to recover Primus on-wire bytes. Client lib served at `/build/primus.js` + `/primus/primus.js`. **`kind+u32BE+len+payload` still app `wire/` capture, not raw Primus WS.**
- **`server/src/m1.mjs` M1c+M2.** TWO loopback listeners (login 8787, game 8788; `SelectedServerData{address:127.0.0.1,port,_access}`→2nd; never reuse). Recorded order. `ProtocolRequired`,`HelloConnect`,`login`,`IdentificationSuccess(+WithLoginToken ready)`,`ServersList`,`ServerSelection`,`SelectedServerData`,`HelloGame`,`AuthenticationTicket`,`AuthenticationTicketAccepted`,`CharactersList`,`CharacterFirst/Selection`,`CharacterSelectedSuccess`,`CharacterSelectedForce`. **`BasicPingMessage`→`BasicPongMessage{quiet}` echoing quiet, immediate.** `messageSequence`. **Only registry server names emitted; unknown inbound logged; `notImplemented` logged.** M3 `commit` + SQLite; **NAIVE untouched; nothing hardened.** M2 session+map. M0 `/__identity` reused.
- **`server/src/stub.mjs` rebuilt on Primus** (M1a-1 HelloConnect-only; emits exactly one; holds; captures raw `wire/real/` synthetic=false; serves Primus lib). 
- **Verified with my OWN `primus-client` (NOT unmodified game client):** login conn `ProtocolRequired→HelloConnect→IdentificationSuccess→ServersList`, `BasicPong` echoed; game conn `ProtocolRequired→HelloGame→AuthTicketAccepted→CharactersList→CharacterSelectedSuccess→CharacterSelectedForce→messageSequence(M2)`. salt+key echoed plain; no crypto. 
- **M1a-1 (unmodified 1.75 client + real `login`, synthetic=false committed) NOT verified** (can't run unmodified client + no production here). **M1c/M2 gate (unmodified client 60s/5min zero drop) NOT verified.** `wire/real/` empty. **T1–T6 UNSUPPORTED.** No production. No hardening.
