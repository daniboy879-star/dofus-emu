# Dofus Touch client map (capture rig)

## Scope

- Workspace: `/home/sao/Documents/dofus-emu`
- Client bundle (identical copies): `client/www/build/script.js`, `desktop/client/www/build/script.js` (5,400,873 bytes, 444 lines, md5 `db4518930eeb71d2b9068f61500eafcc`)
- Client version markers in bundle: `window.buildVersion="1.74.13"`, `window.appVersion="3.4.6"` strings present in bundle; standalone shim defaults `appVersion=3.14.2`, `buildVersion=1.74.8`, `versionCode=3014002` (`client/www/js/cordova-standalone-shim.js:77-84`). `capture/run.py` pins the query params it uses: `appVersion=3.14.3, buildVersion=1.74.8, versionCode=3014003` and records `bundle_sha256` in `capture/version.json`.

## Bundle structure

- `client/www/` is a Cordova-style web app. Entry pages: `client/www/index.html` (Cordova loader), `client/www/standalone.html` (desktop/webview2 standalone).
- `standalone.html` loads `build/styles-native.css`, shims (`js/cordova-standalone-shim.js`, `js/cdn-relay-shim.js`, `js/compat-shim.js`), then `build/script.js` (`client/www/standalone.html:49-54`).
- `build/script.js` is a webpack bundle (minified, single giant program). I beautified it with Prettier 3.6.2 (`capture/package.json`) to `client/beautified/script.js` (7.5M, 173k lines) for inspection. Beautification changes whitespace only; it is not semantic deobfuscation.
- `client/www/build/script.js` is the UI/game client. The binary Dofus wire protocol codec/Primus transport is not present as a readable registry in this repo; `build/primus.js` is referenced by `scripts/proxy_check.js` and `scripts/dofus-net-proxy.go` but not present in the workspace.
- No numeric message registry in this build: message ids on the wire are human-readable names (`*Message`). Direction is inferred from call sites (`sendMessage` = client, `.on/.once` handlers = server). Field types are not declared in the bundle; they are observed at runtime.
- `proto/extract_protocol.js` extracts 843 message names from `client/beautified/script.js` (252 client-only, 591 server-only, 0 both, 617 without statically recoverable fields). Output: `proto/messages.json`, `proto/enums.json`.

## Socket layer / message dispatch (measured)

- `window.dofus.connectionManager` is the app-level connection facade (bundle token context around offset 129140/134476/1943291 in minified `script.js`). It is an EventEmitter-like object with `eventHandlers`, `sendMessage`, `send`, `connect`, `disconnect`.
- Outbound app messages: `connectionManager.sendMessage(name, data)` -> `send("sendMessage", {type:name, data:data})` -> Primus `d.write({call:e,data:i})` (bundle ~offset 266000, beautified line context around 18 in minified; see subagent extract).
- Inbound: Primus `data` handler receives already-decoded objects and emits by `e._messageType`; sequence wrappers use `SequenceStartMessage`/`SequenceEndMessage` -> `messageSequence` (bundle ~offset 265598).
- There is **no numeric message registry** in this build: no `MessageId`, `protocolId`, `ProtocolTypeManager`, `writeVarInt/readVarInt` for Dofus messages. Message ids on the wire are human-readable names (`*Message`). Direction is inferred from call sites (`sendMessage` = client, `.on/.once` handlers = server). Field types are not declared in the bundle; they are observed at runtime.

## Capture hook (pre-TLS JS boundary)

- Server-side injection: `tools/linux-web-server.js` serves `/__capture/inject.js` from `capture/inject.template.js` and injects it into `<head>` when `standalone.html?capture=1` is requested.
- Hook (`capture/inject.template.js`): wraps `WebSocket.prototype.send` and replaces `window.WebSocket` constructor to attach a `message` listener before game handlers. Captures both directions before TLS. Posts frames to `capture/collector.js` (`POST /frame`) as JSON; binary payloads base64; Blob dropped (counted) to avoid stalling the client. Idempotent on collector by `(seq,direction,sha256)`.
- Collector (`capture/collector.js`): append-only `wire/<instance>/client.bin|server.bin` records `[kind:u8][len:u32be][payload]`, `wire/<instance>/index.jsonl`, resumable `capture/state/<instance>.json`. First line of every output file is a JSON header with `client_version`.

## Decode / playtime

- `proto/decode.py` reads wire files, parses Primus JSON envelopes (`{call:"sendMessage",data:{type,data}}`, `_messageType`, `messageSequence`), resolves against `proto/messages.json`, writes `play_<instance>.jsonl`. Unknown/unparseable frames go to `unknown.jsonl` with hexdump; never dropped. Every decoded line carries `raw_sha256`.
- Runtime-observed unknown message names are added to `proto/messages.json` as stubs so decoded frames round-trip through the schema.
- `capture/playtime.py` derives `playtime.jsonl` from decoded play frames. Sources: `CharacterSelectedSuccessMessage`/character selection (identity), `GameContextCreateMessage`/`CurrentMapMessage` (world/zone), fight join/show/end, friend/contact presence messages where available. Segments merge if gap < 120s; close on explicit disconnect/socket_close or 15-minute silence, tagged in `close_reason`. Never inferred from mere absence of frames.

## Presence / fight frame origins (from trajectories)

Observed in `dofus-network/trajectories/play_dofus-05.jsonl`:

- Identity/session anchors: `IdentificationSuccessMessage` (recv), `CharacterSelectedSuccessMessage` (recv, infos.id/name/level), `CharacterSelectionMessage`/`CharacterFirstSelectionMessage` (send).
- World/zone: `GameContextCreateMessage` (recv, context=1), `CurrentMapMessage` (recv, mapId), `MapInformationsRequestMessage` (send), `ChangeMapMessage` (send), `MapComplementaryInformationsDataMessage` (recv, actors/subAreaId/mapId; often large/truncated by old recorder).
- Fight: `GameFightJoinMessage`, `GameFightShowFighterMessage` (fighter contextualId/team/stats), `GameFightStartingMessage`, `GameFightStartMessage`, `GameFightEndMessage` (duration, results[].id). Client sends `GameFightReadyMessage`, `GameFightTurnReadyMessage`, `GameFightTurnFinishMessage`, `GameActionAcknowledgementMessage`.
- Presence/contact: `FriendsGetListMessage`/`FriendsListMessage`, `FriendWarnOnConnectionStateMessage`, `GuildMemberWarnOnConnectionStateMessage`, `IgnoredGetListMessage`/`IgnoredListMessage`, `SpouseGetInformationsMessage`/`SpouseStatusMessage`. No explicit generic `Presence*` wire name observed.
- Disconnect: `disconnect`/`disconnecting` event reasons, `serverDisconnecting` (`reason`), `SystemMessageDisplayMessage` (`hangUp`).

## Obfuscation / deobfuscation

- Obfuscation encountered: webpack bundle minification (short identifiers, single-line modules, packed arrays). No VM/JSFuck/string-array encryption layer beyond minification observed.
- Deobfuscation applied: Prettier 3.6.2 formatting (`capture/package.json`, `npm run beautify` in `capture/`) producing `client/beautified/script.js`. No symbol recovery/renaming was attempted (would be speculative). Static extraction uses Babel AST over the beautified source.
- Runtime deobfuscation: not needed for capture; the hook wraps the browser WebSocket boundary before TLS and observes decoded app-level messages through existing connectionManager/send wrappers.

## Auth

- OAuth/deeplink: `dofustouch://authorized?code=...` (default redirect). Guest flow uses `POST https://auth.ankama.com/token/create-guest` (`client_id=18`), then `GET /login/ankama-guest?...code_challenge=S256...`, then exchange `POST /token` with `grant_type=authorization_code, code_verifier, redirect_uri`. Measured in `scripts/android-micro-auth.go`.
- Unattended blocker (measured 2026-12-01): guest authorize returned HTTP 202 with CloudFront AWS WAF JS challenge page from this environment; full unattended existing-account login also requires browser/provider interaction/CAPTCHA/2FA as applicable. `auth/auth.py` reuses/refreshes `auth/token.json` without human when refresh token works; first login requires code capture (local callback poll or `--code`).
- Token file: `auth/token.json` (gitignored), includes expiry (`expires_at_epoch`).

## Running

```bash
# install pinned tooling
cd /home/sao/Documents/dofus-emu/capture && npm install --no-audit --no-fund

# beautify bundle (already produces client/beautified/script.js)
cd /home/sao/Documents/dofus-emu && NODE_PATH=capture/node_modules node -e "1"

# extract protocol
cd /home/sao/Documents/dofus-emu && DOFUS_CLIENT_VERSION=$(python3 -c "import hashlib;print(hashlib.sha256(open('client/www/build/script.js','rb').read()).hexdigest()[:12])") NODE_PATH=capture/node_modules node proto/extract_protocol.js

# start capture rig (resumable; kill -9 safe; supervise.sh restarts run.py)
cd /home/sao/Documents/dofus-emu && python3 capture/run.py --instance default

# or keepalive wrapper
nohup /home/sao/Documents/dofus-emu/capture/supervise.sh >/dev/null 2>&1 &

# decode existing wire manually
python3 proto/decode.py --instance default
python3 capture/playtime.py --instance default
```

## Known limits

- Live game-server connectivity/auth is environment-dependent; in this container the client loaded to deviceready but no live game WS frames were observed during a 20s smoke run. The capture boundary is installed and verified by synthetic wire smoke tests.
- Binary protocol fields/types cannot be fully recovered from this bundle build; schema is name/direction/observed-fields. Runtime decode enriches fields.
- `playtime.jsonl` is best-effort from observed messages; character identity requires frames carrying character id/name. Absence of frames never closes a session except the 15-minute silence rule.