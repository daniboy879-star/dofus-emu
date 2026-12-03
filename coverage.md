# coverage.md — STEP 0b emulator message-coverage audit

**Verdict: there is no emulator in this repository.** The coverage gate cannot be
satisfied, so every test in T1–T6 is **UNSUPPORTED**, not FAIL. No test was run
against a server. This document is the audit trail for that conclusion.

Audit date: 2026-12-03. Repo: `/home/sao/Documents/dofus-emu`.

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
