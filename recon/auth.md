# Auth recon (DOFUS Touch)

Date: 2026-12-01  
Workspace: `/home/sao/Documents/dofus-emu` (read-only recon)

## Mission checkpoints

Mission spec to map:

1. `https://auth.ankama.com/login/ankama-guest?client_id=18` -> `dofustouch://authorized?code=...`
2. `GET https://haapi.ankama.com/json/Ankama/v5/Account/CreateToken?game=18` with header `APIKEY`, Origin `https://www.dofus-touch.com`
3. Document APIKEY minting via `/json/Ankama/v5/Api/CreateApiKey`

## 1) Guest OAuth / deeplink flow (code-observed)

### Guest token

`scripts/android-micro-auth.go`:

- `POST https://<authHost>/token/create-guest` (default authHost `auth.ankama.com`, env `DOFUS_ANKAMA_AUTH_HOST`)
- Body `application/x-www-form-urlencoded`: `client_id=18`
- Headers: `Content-Type: application/x-www-form-urlencoded`, `User-Agent: <android UA>`, `Origin: https://www.dofus-touch.com`, `Referer: https://www.dofus-touch.com/`, `X-Requested-With: com.ankama.dofustouch` (env override `DOFUS_ANKAMA_PACKAGE_ID`)
- Response JSON: `{ "token": "..." }`
- Errors handled: 403 treated as CloudFront WAF/datacenter block; non-200 error.

### Authorize URL (PKCE S256)

`scripts/android-micro-auth.go` generates PKCE verifier/challenge (`base64.RawURLEncoding`, SHA256):

- `GET https://<authHost>/login/ankama-guest?client_id=18&code_challenge=<challenge>&redirect_uri=<urlencoded redirect>&origin_tracker=https://www.dofus-touch.com/&token=<guestToken>`
- Default redirect: `dofustouch://authorized`
- Client does not follow redirects to `dofustouch://` or `login-authorized`.
- Observed/coded outcomes: 202 = CloudFront AWS WAF JS challenge (`window.gokuProps` mentioned), 403 = throttle/IP block, 301/302 = redirect location.

### Deeplink/code capture

- `client/www/js/cordova-standalone-shim.js`: `window.__onDeepLinkCallback` converts `dofustouch://...` to parseable URL and fires `IonicDeeplink.fire({host,path,queryString,url})`; also polls `/__oauth_poll` for browser fallback.
- `desktop/WebView2ClientForm.cs`: intercepts `dofustouch://`/`login-authorized?code=` navigations, normalizes to `dofustouch://authorized?<qs>`, dispatches to app; has WAF challenge overlay/retry and CloudFront block detection.
- `scripts/dofus-net-proxy.go`: serves `/authorized`, `/login-authorized`, `/oauth/callback` HTML helper that calls opener `__onDeepLinkCallback` and redirects to `dofustouch://authorized...`.

### Code exchange (OAuth token endpoint)

`scripts/android-micro-auth.go` and `desktop/WebView2ClientForm.cs` guest probe:

- `POST https://auth.ankama.com/token`
- Body form: `grant_type=authorization_code&client_id=18&code=<code>&code_verifier=<verifier>&redirect_uri=dofustouch://authorized`
- Headers include `Content-Type: application/x-www-form-urlencoded`; Android micro-auth also sends UA/Origin/Referer/X-Requested-With. WebView2 probe attempts in-popup fetch and native host-side variants to leverage WAF cookies.
- Response parsed by micro-auth: `access_token`, `refresh_token`, `account_id`, `login`, `password`, `expires_in`. WebView2/shim bridge expects `access_token`, `refresh_token`, `guest_credentials`.

## 2) Haapi API key minting (client-observed)

From `client/beautified/script.js` (Haapi layer):

- Base URL: `https://haapi.<hostname>/json` (`HaapiConfig.getBaseUrl()`).
- API key create: `Ankama/v5/Api/CreateApiKey` (`/Ankama/v5/Api/CreateApiKey`).
- `createApiKey(params, opts, cb)` sets `params.game_id = haapiConfig.getGameId()` and POSTs form-urlencoded via `postDirectly`.
- `postDirectly`: `Accept: application/json`; if existing haapi key, sets `apikey` header (lowercase in code); body serialized as form-urlencoded.
- Callers: login with credentials calls `createApiKey({login,password,...})`; guest validate/register path creates API key then uses webauth validate guest token.
- Refresh/delete also exist: `RefreshApiKey` (POST with `game_id`, `refresh_token`, `long_life_token`), `DeleteApiKey`.

**Mission check:** APIKEY minting endpoint path matches `/json/Ankama/v5/Api/CreateApiKey` on haapi host. Exact client body includes `game_id` and caller credentials/certificate params; diagnostic tools in repo may differ.

## 3) Haapi CreateToken (client-observed)

From `client/beautified/script.js`:

- `Ankama/v5/Account/CreateToken` path.
- `createToken(params, cb)`: `params.game = haapiConfig.getGameId()`; `fetchDirectly(baseUrl + "/Ankama/v5/Account/CreateToken", params, cb)`.
- `fetchDirectly`: GET, query string params, headers `Accept: application/json`; if haapi key present sets `APIKEY: <key>` (uppercase in code).
- `createTokenWithCertificate` decodes certificate and passes cert params.

**Mission check:** `GET https://haapi.ankama.com/json/Ankama/v5/Account/CreateToken?game=18` with `APIKEY` header is consistent with client code for game_id 18. `Origin: https://www.dofus-touch.com` is plausible/required by mission spec; browser may send it, but the beautified client code does not explicitly set Origin in `fetchDirectly`.

## 4) Actual token -> game/login handshake

See `recon/transport.md` for socket details. Summary:

- Login Primus open -> `connecting` -> `HelloConnectMessage {salt,key}` -> client sends `login` with credentials/token/salt/key object -> `IdentificationSuccess*` -> `ServersListMessage`.
- `ServerSelectionMessage {serverId}` -> `SelectedServerDataMessage {address,port,ticket,_access,...}`.
- Game Primus switch to `_access` -> `HelloGameMessage` -> `AuthenticationTicketMessage {ticket,lang}` -> `AuthenticationTicketAcceptedMessage`.

Game server address comes from `SelectedServerDataMessage`, not hardcoded.

## 5) Discrepancies / risks

- **Two token systems:** OAuth code -> `auth.ankama.com/token` (access/refresh) and Haapi `Account/CreateToken?game=...` (game API key/token) are different endpoints. Do not collapse them.
- **Header casing:** `fetchDirectly` uses `APIKEY`, `postDirectly` uses `apikey` in this client build; verify against live capture.
- **WAF blocker:** guest authorize can return 202 AWS WAF JS challenge; unattended headless flow is environment-sensitive. Measured 2026-12-01 in this container.
- **Origin header:** mission specifies Origin for CreateToken; client code does not explicitly set it (browser behavior).
- **Credentials in files:** `accounts.txt` exists with guest-format entries; do not expose values. No OAuth access token file committed; runtime token should live in gitignored `auth/token.json`.
