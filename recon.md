# STEP 1 — RECON: Dofus Touch client build 1.75.0

## STEP 0 addendum — current run (measured 2026-12-03)

Host type for the currently running client is **neither (A) nor (B) as defined**: it is a
real JS client rendered by **WebKitGTK 4.1 via Photino**, not Chromium. There is **no CDP
endpoint on 9222** (`curl http://127.0.0.1:9222/json/version` → connection refused) and no
Chromium process. `Network.webSocket*` is therefore unavailable.

Observable surfaces on this host:
- In-page JS via the app's own agent bridge: `POST http://127.0.0.1:8893/directive`
  (Bearer secret in `~/.local/share/DofusFarm/local_secret`), which runs
  `window.__agentDirective(...)` inside the page.
- `window.dofus.connectionManager.sendMessage` / the client's `_messageType` bus.
- Local relay `dofus-net-proxy` on `127.0.0.1:8880` (HTTP/TLS proxy, not a frame logger).
- Process-level sockets: `WebKitNetworkProcess` holds the game TLS connection
  (observed ESTAB 192.168.1.22:42852 → 54.81.172.35:443).

The "CDP on Chromium 158" paragraph below describes an earlier standalone run and does not
match the current process tree.

## Host type: (A) REAL WEB CLIENT

Confirmed via CDP on Chromium 158.0.8127.107. The Dofus Touch Cordova bundle is served
from `http://127.0.0.1:8765/standalone.html` (local node web server), rendered in a real
browser window. CDP can see:
- `Network.webSocketCreated` / `Network.webSocketFrameSent` / `Network.webSocketFrameReceived`
- `Runtime.evaluate` against `window.*` (dofus, connectionManager, gui, Primus, etc.)
- All loaded script URLs

Not case (B) Android mirror — no scrcpy/TouchMirror, no canvas-only surface. The JS
protocol layer is directly observable.

---

## Network destinations

| Destination | Port | Protocol | Purpose |
|---|---|---|---|
| `dt-proxy-production-login.ankama-games.com` | 443 | WSS + HTTPS | Login server WS + config API |
| `haapi.ankama.com` | 443 | HTTPS | HAAPI account/API (CreateToken, CreateApiKey, Cms, Forum) |
| `dofustouch.cdn.ankama.com` | 443 | HTTPS | CDN assets (build/script.js, styles, ui) |
| `static.ankama.com` | 443 | HTTPS | Static images (CMS content) |
| `dofustouch-logstash-clients.ankama-games.com` | 443 | HTTPS | Analytics/logging |
| `shop-api.ankama.com` | 443 | HTTPS | Mega shop / IAP |
| `auth.ankama.com` | 443 | HTTPS | OAuth / guest token |
| `play.google.com/store` | 443 | HTTPS | Store link (not used at runtime) |
| `go.ankama.lan` | 443 | HTTPS | Internal (not reachable) |

Two layers confirmed:
- **HAAPI / account / shop over HTTPS** — auth, goultines, IAP receipts
- **Game server over WSS with custom JSON framing** — Primus-based binary protocol replacement

---

## WS connection URL

```
wss://dt-proxy-production-login.ankama-games.com/primus?STICKER=<sessionId>&_primuscb=<cb>
```

- `STICKER` = `window.Config.sessionId` (e.g. `T1L2QKEC76z7a1Ic`)
- `_primuscb` = Primus callback ID (e.g. `Q8z4W-Q`)
- Transport: Primus Spark over native WebSocket (`manual: true`, strategy `disconnect,timeout`)

---

## Message framing

**No binary framing. No cipher.** Messages are plain JSON over WebSocket text frames
(opcode 1, unmasked inbound / masked outbound as per WS spec).

### Outbound (client → server)
```json
{"call":"sendMessage","data":{"type":"<MessageName>","data":{...fields...}}}
```

### Inbound (server → client)
```json
{"_messageType":"<MessageName>",...fields...}
```

### Sequence grouping
Inbound messages may be wrapped:
```json
{"_messageType":"messageSequence","sequence":[<msg1>,<msg2>,...]}
```
`SequenceStartMessage`/`SequenceEndMessage` bracket grouped messages.

### Connection flow (login server)
1. WS open → send `{"call":"connecting","data":{"language","server":"login","client":"android","appVersion","buildVersion"}}`
2. Server → `HelloConnectMessage` {salt, key}
3. Client → `{"call":"sendMessage","data":{"type":"login","data":{"username","token","salt","key",...}}}`
4. Server → `IdentificationSuccessMessage` / `IdentificationFailedMessage` / `ConnectionFailedMessage`
5. Server → `ServersListMessage` {servers: [...]}

### Connection flow (game server)
1. `ServerSelectionMessage` {serverId}
2. Server → `SelectedServerDataMessage` {ticket, address, port, _access}
3. WS switch to game server via `M.switchToGame(_access)`
4. Send `{"call":"connecting","data":{"address","port","id"}}`
5. Server → `HelloGameMessage`
6. Client → `AuthenticationTicketMessage` {ticket, lang}
7. Server → `AuthenticationTicketAcceptedMessage`

---

## Protocol version

- `window.buildVersion` = **1.75.0**
- `assetsVersion` = **3.4.6** (from `client/www/build_stamp.json`)
- `staticDataVersion` = **1.44.11**
- `window.appInfo.version` = set from `?appVersion=` URL param (default null)

**CRITICAL FINDING:** The live login server rejects our client build with
`ConnectionFailedMessage {reason: "INCOMPATIBLE_APP_VERSION"}` immediately after the
`connecting` message, before any `HelloConnectMessage` is sent. The client bundle
(1.75.0 / assets 3.4.6) is outdated relative to the live server. A full handshake
could not be completed.

---

## Cipher / key derivation

**No message-level cipher detected.** WS frames carry plain JSON. The `salt` and `key`
from `HelloConnectMessage` are sent back in the `login` call as authentication
credentials, not used to encrypt messages. Crypto code in the bundle
(crypto-browserify, AES, PBKDF2) is used for Ankama certificate handling, not WS message
encryption.

---

## Message type names

863 unique `_messageType` values extracted from the client bundle. Saved to
`msgids.json`. No numeric protocol IDs exist on the JSON-over-WS wire — messages are
addressed by string name only. Map by name, not by number.

Relevant message types for dupe testing:

| Category | Message types |
|---|---|
| Login/handshake | HelloConnectMessage, ProtocolRequired, ConnectionFailedMessage, IdentificationSuccessMessage, ServersListMessage |
| Game server | SelectedServerDataMessage, AuthenticationTicketMessage, HelloGameMessage, AuthenticationTicketAcceptedMessage |
| HDV (market) | ExchangeBidHouseBuyMessage, ExchangeBidHouseListMessage, ExchangeBidHouseTypeMessage, ExchangeBuyMessage, ExchangeSellMessage, ExchangeObjectMoveMessage, ExchangeObjectMovePricedMessage, ExchangeStartAsVendorMessage, ExchangePlayerRequestMessage |
| NPC / shops | ExchangeBuyMessage, ExchangeSellMessage, ExchangeShowVendorTaxMessage, NpcDialogReplyMessage, NpcGenericActionRequestMessage |
| Player trade | ExchangePlayerRequestMessage, ExchangeHandleMountStableMessage |
| Inventory | ObjectUseMessage, ObjectSetPositionMessage, ExchangeObjectMoveMessage |
| Fight | GameRolePlayPlayerFightRequestMessage, GameActionFightSpellCastMessage, GameFightTurnStartMessage, GameFightTurnEndMessage, GameFightSpectateMessage |
| Achievement | AchievementFinishedMessage, AchievementListMessage, AchievementRewardRequestMessage, AchievementRewardSuccessMessage |
| Movement | ChangeMapMessage, GameMapMovementRequestMessage |
| Session | BasicPingMessage, BasicPongMessage, BasicLatencyStatsMessage, BasicLatencyStatsRequestMessage, SequenceStartMessage, SequenceEndMessage |

---

## Deliverables

- `recon.md` — this file
- `msgids.json` — 863 message type names (name → id, id=null since no numeric IDs on wire)
- Next: STEP 2 harness (`harness.js` with `send()`, `snapshot()` hooks)
