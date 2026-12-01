# Transport recon (DOFUS Touch)

Date: 2026-12-01  
Workspace: `/home/sao/Documents/dofus-emu`

## Sources

- `client/www/build/script.js` (minified bundle, sha256 e2725d96ce82176bb32c1f51490f15d8c56da0bf3c9c006f501a4255d9f4e19f, 5400873B)
- Remote login-host script fetched for comparison: `https://dt-proxy-production-login.ankama-games.com/build/script.js` (sha256 1b82ed13d74dd7673c357724239fda0878ba50a3759263bf82940a108208460a, 5398030B), saved as evidence hash in `recon/remote_script.sha256`
- `scripts/dofus-net-proxy.go`
- `dofus-network/trajectories/play_dofus-01.jsonl` (observed decoded payloads)
- `dofus-network/docs/PROTOCOL_NOTES.md`

## Endpoint / transport

### Login/config

From `client/www/build/script.js:14` (minified, extracted by grep):

- Login host resolver: `function r(){if(F)return F;var e=window.appInfo||{};return e.server?e.server:"https://dt-proxy-production-login.ankama-games.com"}`
- Sticky session URL: appends session id query param when `window.Config.sessionId` is set (`function a(e){... encodeURIComponent(window.Config.sessionId)}`).
- Config: `b.loadJson(r()+"/config.json?"+E.stringify(i),...)`
- Primus client: `b.loadScript(r()+"/build/primus.js",e)` when `window.Primus` absent.

### Socket abstraction

From `client/www/build/script.js:18`:

- `var o=window.Primus,... d=new o(i,{manual:!0,strategy:"disconnect,timeout",reconnect:{max:5e3,min:500,retries:a}})... d.open()`
- Events: `open`, `data`, `reconnect scheduled`, `offline`, `online`, `end`, `error`.
- Outbound: `sendMessage(name,data)` -> `send("sendMessage",{type:name,data:data})` -> `d.write({call:e,data:i})`.
- Inbound: `data` emits decoded object; non-sequence dispatch by `_messageType`. `SequenceStartMessage`/`SequenceEndMessage` wrap into `messageSequence`.

**Transport qualification (measured):** Primus abstraction is explicit. A literal `wss://` string was not found in `client/www/build/script.js` by grep; the concrete wire scheme is negotiated by the Primus client/server. Local proxy code treats game/login tunnels as CONNECT/WebSocket-capable (`Upgrade: websocket` -> `handleWebSocket`, CONNECT -> tunnel), consistent with WebSocket transport.

## Handshake after token (app-level, measured)

From `client/www/build/script.js:14`:

### Login server

1. `_.connect(t.logger,a(r()))` opens Primus to login host/sticky URL.
2. On `open`: send `connecting` with `{language:window.Config.language, server:"login", client:L.os, appVersion:B, buildVersion:P}`.
3. On `HelloConnectMessage`: store `salt`,`key`; send `login` with credentials object `Z={username:null,token:null,forcedAccount:null,salt:null,key:null}` populated.
4. On `IdentificationSuccessMessage` / `IdentificationSuccessWithLoginTokenMessage`: account/session established.
5. On `ServersListMessage`: server list stored.

### Game server select/access

1. Send `ServerSelectionMessage { serverId }`.
2. Receive `SelectedServerDataMessage`: capture `ticket`, `address`, `port`, `_access`; `_.switchToGame(a(e._access))`.
3. On game socket `open`: send `connecting` with `{address:o,port:r,id:e}`.
4. On `HelloGameMessage`: send `AuthenticationTicketMessage { ticket:n, lang:window.Config.language }`.
5. On `AuthenticationTicketAcceptedMessage`: complete access / load language.
6. On `AuthenticationTicketRefusedMessage`: fail.

`client/www/build/script.js:18` shows `switchToGame` stores target `M=e`, disconnects `SWITCHING_TO_GAME`, then reconnects to `M` on socket `end`.

## Where game server address comes from

From client and trajectory evidence:

- Source: `SelectedServerDataMessage` fields `address`, `port`, `ticket`, `_access` (not hardcoded for selected server).
- Observed trajectory example (`dofus-network/trajectories/play_dofus-01.jsonl`, ticket redacted):  
  `{"_messageType":"SelectedServerDataMessage","serverId":533,"address":"172.29.2.186","port":5555,"canCreateNewCharacter":true,"ticket":"[redacted]","_isInitialized":true,"_access":"https://dt-proxy-production-canada.ankama-games.com"}`  
  **Hard fact (2026-12-01):** `port=5555` is metadata/not externally dialable; nmap `-Pn -p 443,5555 --reason` shows 443 open, 5555 filtered on login/early/canada proxies. Game path is WSS/443 via Primus; no raw TCP tap.

## Proxy/tunnel evidence

`scripts/dofus-net-proxy.go`:

- CONNECT tunnel: `handleConnect` hijacks, dials upstream, writes `HTTP/1.1 200 Connection Established\r\n\r\n`, then `pipeTunnel`.
- WebSocket upgrade: `Upgrade: websocket` -> `handleWebSocket`, rewrites/sanitizes headers, then `pipeTunnel`.
- Allowed destinations include `dofus.local`, `dofus.localhost`, `*.ankama.com`, `*.ankama-games.com`, `*.dofus-touch.com`.
- `doDial` maps `dofus.local|dofus.localhost` to `loginHost:port` (default login host `dt-proxy-production-login.ankama-games.com`, env/flag override).
- `isGameDestination` treats ankama/dofus-touch/dofus.local as game traffic.

## Unknowns / to confirm in live capture

- Exact Primus transport negotiated in current build (ws/wss/xhr polling fallback) - not hardcoded in bundle strings inspected.
- Exact session query param name used by `a(e)` sticky URL helper (obfuscated variable in minified code; behavior observed).
- Login `IdentificationMessage` crypto/wire details below Primus abstraction - not fully visible in beautified app layer.
