# proto/contract.md — Dofus Touch 1.75 message contract (zero-traffic extraction)

Built from the client itself (no production traffic): `proto/messages.json`
(843 messages, `id_kind=wire_name`, `id==name`, extracted from
`client/beautified/script.js`, source locations included there), the loaded
`desktop/client/www/build/script.js`, and **recorded production transcripts**
(`dofus-network/trajectories/play_*.jsonl`, decoded `decoded/`,
`tools/extract_decoded.py`). Framing: `proto/framing.md`.

**Message id = wire name. No numeric ids.** See `msgids.json` (843, sha256
`bba04558…`).

## ⚠️ 1.75 handshake ≠ requested order

**Actual 1.75 (client `client/beautified/script.js` lines ~5400-5515 + `connectionManager` ~10248 + proto + recorded), NOT user's list.**

**Transport:** Primus. `connectionManager.sendMessage(name,data)`→`primus.write({call:'sendMessage',data:{type:name,data}})`; `send(call,data)`→`primus.write({call,data})`. Primus lib `/build/primus.js` CDN-served; **raw WS framing NOT recoverable offline** (instance module-scoped; no eval; no raw capture; no prod). `kind+u32BE+len+payload` = app `wire/` capture, NOT raw Primus WS. (Earlier "no ProtocolRequired/HelloGame/..." claims were wrong — minified build + sparse recording hid them; `client/beautified` proves them.)

**Connection 1 — login (`dt-proxy-production-login...`; locally `127.0.0.1`):**
1. `open`→`connecting`. `ProtocolRequired{requiredVersion,currentVersion}` inbound (logged, not blocking).
2. `HelloConnectMessage{salt,key}` → `login`. **`login`=`{username,token,forcedAccount,salt,key}` — NOT crypto; salt+key echoed PLAIN.** `username`=accountId; `token`=HAAPI token (plain); `forcedAccount`. `login`=Primus `send`, NOT `_messageType`. **No app-level crypto.**
   - inbound `IdentificationSuccessMessage` OR `IdentificationSuccessWithLoginTokenMessage`. `NicknameRegistrationMessage`/`NicknameAcceptedMessage`. `ConnectionFailedMessage`,`IdentificationFailedMessage`,`IdentificationFailedForBadVersionMessage`,`IdentificationFailedBannedMessage`.
3. `ServersListMessage{servers[]}`→`ServerSelectionMessage{serverId}`. `SelectedServerDataMessage{ticket,address,port,_access,serverId,canCreateNewCharacter}`→`SelectedServerRefusedMessage`. **`_access`/address+port = game server; `switchToGame`; locally `127.0.0.1`.** `ticket`=AuthenticationTicket.

**Connection 2 — game (`_access`/address:port; locally `127.0.0.1`, SEPARATE listener):**
4. `open`→`connecting{address,port,id}`. `ProtocolRequired`. **`HelloGameMessage`→`AuthenticationTicketMessage{ticket,lang}`.** `AuthenticationTicketAcceptedMessage`/`AuthenticationTicketRefusedMessage`.
5. `CharactersListRequestMessage`→`CharactersListMessage`. `CharacterFirstSelectionMessage{id,doTutorial}` (first) / `CharacterSelectionMessage{id}`. `CharacterSelectedSuccessMessage{infos}` + `CharacterSelectedForceMessage`.

**`IdentificationMessage` absent; `CredentialsAcknowledgementMessage` in proto but not `dofus.login`, not observed.** `ProtocolRequired`/`HelloGame` NOT absent. `BasicPingMessage{quiet}`→`BasicPongMessage{quiet}` + `sendPing`; pong immediately.

## M1 messages (field spec from `proto/messages.json`; `*`=observed in recorded 1.75; `†`=in proto but not observed inbound; `‡`=absent from 1.75)

| message | dir | fields | notes |
|---|---|---|---|
| `connecting` | client(Primus) | `language,server,client,appVersion,buildVersion` | not `_messageType`* |
| `HelloConnectMessage` | server | `salt:str, key:int[]` | * |
| `login` | client(Primus) | `username,token,salt,key` | not `_messageType`*; crypto unverified |
| `ProtocolRequired` | server | `requiredVersion:int,currentVersion:int` | *present; logged not blocking; login+game* |
| `HelloGameMessage` | server | — | *present (game conn → AuthTicket)* |
| `IdentificationMessage` | client | (n/a) | **‡ absent from 1.75** |
| `IdentificationSuccessMessage` | server | `login,nickname,accountId:int,communityId:int,hasRights:bool,secretQuestion,subscriptionEndDate:int,wasAlreadyConnected:bool,accountCreation:int,hasConsoleRight:bool` | * |
| `CredentialsAcknowledgementMessage` | server | — | in proto; not `dofus.login`, not observed; NOT absent |
| `ServersListMessage` | server | `servers[]` | * (1.75; `GameServerInformations`) |
| `ServerSelectionMessage` | client | `serverId:int` | * |
| `SelectedServerDataMessage` | server | `serverId:int,address:str,port:int,canCreateNewCharacter:bool,ticket:str` | *; starts conn 2; point `address`=127.0.0.1 |
| `AuthenticationTicketMessage` | client | `ticket:str,lang:str` | * (conn 2) |
| `AuthenticationTicketAcceptedMessage` | server | — | * |
| `CharacterFirstSelectionMessage` | client | `id:int,doTutorial:bool` | * |
| `CharacterSelectionMessage` | client | `id:int` | * |
| `CharacterSelectedSuccessMessage` | server | `infos:object` (`CharacterBaseInformations`+`EntityLook`) | * |
| `CharacterSelectedForceMessage` | server | — | *present (listened); not observed in recorded* |
| `CharactersListMessage` | server | `hasStartupActions:bool,characters[],characterSlots:int` | *present; via `CharactersListRequestMessage`* |
| `BasicPingMessage` | client | `quiet:bool` | *; client→server |
| `BasicPongMessage` | server | `quiet:bool` | *; respond immediately |

## M2 — session & map (`proto/messages.json`)

`GameContextCreateRequestMessage`→`GameContextCreateMessage{context:int}`;
`CurrentMapMessage{mapId,mapKey}`; **`MapComplementaryInformationsDataMessage`**
`{subAreaId,mapId,houses[],actors[],interactiveElements[],statedElements[],obstacles[],fights[],tacticalModeId,instantiated,parallel,heroRestrictions,coloredCells[]}`;
`GameRolePlayShowActorMessage`; `CharacterStatsListMessage{stats}`;
`InventoryContentMessage{objects[],kamas:int}`; `SpellListMessage{spellPrevisualization,spells[]}`;
`ShortcutBarContentMessage{entityId,entityType,barType,shortcuts[]}`;
**`KamasUpdateMessage{kamasTotal,gameMode}`** (proto empty; handler reads `kamasTotal`; NOT unverified); `BasicTimeMessage{timestamp,timezoneOffset}`;
`TrustStatusMessage{trusted:bool}`; `ServerSettingsMessage{lang,community,gameType}`;
`ServerOptionalFeaturesMessage{features[]}`; `ServerSessionConstantsMessage`;
`AccountCapabilitiesMessage`; `QueueStatusMessage`. `KamasUpdateMessage` field = **`kamasTotal`** + `gameMode` (`storeValueAndEmit(...,'kamas',e.kamasTotal,...)`); proto `fields` empty but handler source-confirmed.
Roleplay rendering + walk need actor/map fields not exhaustively verified.

## Inbound handling

- Only **emit names already in the client registry** (`proto/messages.json`
  `direction=server`; `client/beautified/script.js` handlers). **Unknown inbound
  names are silently dropped.** (Runtime whitelist can't be dumped without
  arbitrary eval; registry + recorded inbound is the proxy.)
- `messageSequence` batch: iterate `sequence[]`.
- **Log every inbound name not implemented + every outbound name the client drops.**
- `BasicPongMessage` required. **Framing errors = silent disconnect, no error message.**

## HAAPI (login; contract discipline; recorded + `desktop/netsettings.cs`)

- config `GET /config.json` (or `https://dt-proxy-production-login.ankama-games.com/config.json`)
  → `{haapi.id:18, haapi.hostname, base.../json, webAuth.clientId:18}`.
- `POST /json/Ankama/v5/Api/CreateApiKey` (urlencoded `login`,`password`,`game_id=18`)
  → `{key, account_id, refresh_token}`; **guest: `login`,`password`,`game_id=18`**
  to `/json/Ankama/v5/Api/CreateApiKey`; `/ankama-guest/authorize` **not used**
  (HTTP 403). `POST /json/Ankama/v5/Api/CreateToken`→`{token}`;
  `GET /json/Ankama/v5/Account/Account`; `GET /json/Ankama/v5/Shield/SecurityCode`;
  `POST /json/Ankama/v5/Shield/{ValidateCode,ValidateOtp}`.
- Local stub must return shapes client accepts or it never reaches game server.
  Local `config.json` points `hostname`/base to `127.0.0.1`.
- `appVersion=4.0.0` query + `DOFUS_APP_VERSION` override (else `INCOMPATIBLE_APP_VERSION`).

## Source locations

- `proto/messages.json` per-message `source` (`client/beautified/script.js:NNNNN`).
- `proto/framing.md`, `tools/wire_read.py`→`proto/wire_read.py`, `proto/decode.py`,
  `tools/export_wire.py`, `tools/test_export_wire.py`, `wire/fixtures/`.
- Recorded: `dofus-network/trajectories/play_*.jsonl`, `decoded/*.jsonl`.
- `desktop/netsettings.cs`, `desktop/agentbridge.cs`, `scripts/mobile-disguise.js`.
- **Not implemented; no gate claimed.** `CredentialsAcknowledgement`/`Identification`/
  `ProtocolRequired`/`HelloGame`/`CharacterSelectedForce` listed only as
  "absent in 1.75", not as steps to emit. Fixtures synthetic; **not** verified
  against raw production bytes (M1a).
