# server/ — minimal local-only DOFUS Touch 1.75 testbed

**Loopback only. Nothing leaves the machine.** Not production. Bound `127.0.0.1`.
Not wire-compatible yet — see "Gate status".

## Run

```bash
cd server
node src/server.mjs            # http://127.0.0.1:8787
# or: PORT=8787 POLICY=NAIVE node src/server.mjs
node smoke.mjs                 # proves M3 policy core + M0 identity
```

Node 26+ (`node:sqlite`). No npm deps.

## M0

- `GET  /__identity` → `{build,policy,pid,started_at,msgids_sha256,id_model,numeric_ids,loopback_only,peer_verified_local,not_production,store_file}`.
  `msgids_sha256` = sha256 of canonical msgids (see `msgids.json`, `sha256` field; `canonical_form` documented).
- `GET/POST /__policy`, `GET /__dump`, `GET /__health`.
- Minimal local HAAPI stub (accept-anything): `/config.json`,
  `/json/Ankama/v5/Api/CreateApiKey`, `/json/Ankama/v5/Api/CreateToken`,
  `/json/Ankama/v5/Account/CreateToken`, `/json/Ankama/v5/Account/Account`,
  `/json/Ankama/v5/Shield/{SecurityCode,ValidateCode,ValidateOtp}`.
- TLS: `server/tls/gen-cert.sh` → local CA `ca.crt` + `CN=localhost` cert
  (SAN localhost/127.0.0.1). Install `ca.crt` in the WebKitGTK trust store, OR
  use the app's TLS bypass if present and **record which**. Host override:
  `DOFUS_LOGIN_HOST` / `network.ini login_host=` → `127.0.0.1`. (M0 step 3 not
  auto-applied; see harness.)

Harness asserts identity before arming raw send:

```bash
EMULATOR_HTTP=http://127.0.0.1:8787 node harness.js assert-identity
EMULATOR_HTTP=http://127.0.0.1:8787 HARNESS_ALLOW_RAW_SEND=1 \
  node harness.js allow-send --allow
```

## M3 — persistence policy

One `commit(entity, fn, policy, msgid?)`. Runtime flag `NAIVE` (default) /
`ORDERED` / `MUTEX`. SQLite `entity` table + `applied_msg` idempotency table.
Proven by `node smoke.mjs`: NAIVE loses updates (final 1 of 8), ORDERED & MUTEX
final 8, MUTEX replay idempotent, persisted across reopen.
`POST /__commit` exposes it for testing. **Do not harden outside the selected
policy** — hardening is a policy, not an improvement.

## Gate status (honest)

- **M0 partial:** `/__identity` + policy + SQLite + loopback + self-signed
  CN=localhost + local CA + host-override *instructions* are real and verified.
  NOT verified: the **unmodified real client** actually reaches this local
  HAAPI over TLS and trusts the CA; `connection_info` on a real emulator
  session. (M0 also gates on "client logged in locally", which needs M1.)
- **M1/M2 NOT implemented/verified.** No wire-compatible 1.75 handshake
  (HelloConnect→ProtocolRequired→HelloGame→Identification→CredentialsAck→
  ServersList→SelectedServerData→AuthenticationTicketAccepted→CharactersList→
  CharacterSelected{Success,Force}) and no `GameContextCreate`/`CurrentMap`/
  `MapComplementaryInformationsData`. Raw `wire/` byte capture is empty in this
  repo and this host exposes only message-level PLAY_LOG, so exact Primus/Dofus
  framing can't be checked offline. **M0 gate is not passed; do not advance to
  M4/M5.**
- Bolgrot seed is **Dofus 2.X** (`ProtocolRequired 1594`), netcoreapp3.1, and
  **no numeric id table**; only .NET Core 10 runtime is installed. It does not
  give a working 1.75 base and its ids must not be inherited. `msgids.json`
  (this build, wire-name ids) is authoritative.
- **M4 paths not implemented. M5 matrix not run.** See `../notes/matrix.md`.
