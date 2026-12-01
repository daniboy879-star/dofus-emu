# Guest auth attempts

Date: 2026-12-01
Workspace: `/home/sao/Documents/dofus-emu`
Scope: polite, no brute force, no real credentials. Secrets redacted.

## Goal

Automate guest account creation and obtain a game ticket if possible.

Known baseline:
- `POST https://auth.ankama.com/token/create-guest` with `client_id=18` returns 200 with guest token.
- `POST https://haapi.ankama.com/json/Ankama/v5/Api/CreateApiKey` previously returned 422 `"Missing required parameters 'login'"` for all variants tried (`recon/auth_blocked.md`, `decisions.md`).
- `GET https://haapi.ankama.com/json/Ankama/v5/Account/CreateToken?game=18` with invalid `APIKEY` returns 403.

## 1) create-guest full response inspection

Request:
- `POST https://auth.ankama.com/token/create-guest`
- headers: `Content-Type: application/x-www-form-urlencoded`, `Accept: application/json`, Android-like UA, `Origin/Referer: https://www.dofus-touch.com/`
- body: `client_id=18`

Observed (two separate requests, both redacted):
- status: `200`
- keys: `["token"]`
- `token`: `[REDACTED](len=43)`

Finding: create-guest response contains only `token`; no `login`, `password`, `account_id`, or other credential fields were present. Guest login/password therefore cannot be extracted from create-guest alone; the known client path is OAuth authorize (`/login/ankama-guest?...`) -> deeplink code -> `POST /token` exchange, which is WAF-sensitive/unattended-blocked in this environment (see `recon/auth.md`).

## 2) Haapi guest/CreateApiKey/CreateToken probes

Tooling: ad-hoc probe run via `/tmp/opencode/guest_probe.py` (kept secrets in-memory; output redacted). Total 17 HTTP requests including create-guest and dt-proxy checks.

### Haapi Account/CreateGuest (plausible guest endpoint)

All variants returned CloudFront edge 403 HTML (`Request blocked...`), not Haapi JSON:

| variant | method | url | auth | body | status |
|---|---:|---|---|---|---:|
| haapi_CreateGuest_0 | GET | `/json/Ankama/v5/Account/CreateGuest?game=18` | none | none | 403 HTML |
| haapi_CreateGuest_1 | POST | `/json/Ankama/v5/Account/CreateGuest?game=18` | none | form `game=18&game_id=18` | 403 HTML |
| haapi_CreateGuest_2 | POST | `/json/Ankama/v5/Account/CreateGuest?game=18` | none | form `game=18&game_id=18` | 403 HTML |
| haapi_CreateGuest_3 | GET | `/json/Ankama/v5/Account/CreateGuest?game=18` | Bearer guest token | none | 403 HTML |
| haapi_CreateGuest_4 | POST | `/json/Ankama/v5/Account/CreateGuest?game=18` | Bearer guest token | form `game=18&game_id=18` | 403 HTML |
| haapi_CreateGuest_5 | POST | `/json/Ankama/v5/Account/CreateGuest` | none | form `game=18` | 403 HTML |
| haapi_CreateGuest_6 | GET | `/json/Ankama/v5/Account/CreateGuest` | Bearer guest token | none | 403 HTML |

Response body shape (redacted/truncated): CloudFront 403 HTML page, `len=919`, contains "Request blocked. We can't connect to the server for this app or website at this time..."

### Haapi Api/CreateApiKey (guest token variants)

All returned CloudFront 403 HTML in this run:

| variant | auth | content-type | payload fields (no secrets) | status |
|---|---|---|---|---:|
| form_bearer_longlife | Bearer guest token | form | `game_id=18,long_life_token=true` | 403 HTML |
| json_bearer_longlife | Bearer guest token | json | `game_id=18,long_life_token=true` | 403 HTML |
| form_bearer_game | Bearer guest token | form | `game=18` | 403 HTML |
| form_nobearer_longlife | none | form | `game_id=18,long_life_token=true,token=<redacted>` | 403 HTML |

Important: earlier `tools/auth_matrix.py` runs (2026-12-01, recorded in `decisions.md`/`recon/auth_blocked.md`) reached Haapi and got JSON 422 `"Missing required parameters 'login'"`. The current 403 HTML indicates edge/WAF blocking before Haapi application logic; results are inconclusive for endpoint semantics.

### Haapi Account/CreateToken with bearer/direct variants

All returned CloudFront 403 HTML:

| variant | headers | status |
|---|---|---:|
| bearer | `Authorization: Bearer <guest token>` | 403 HTML |
| bearer_origin_www | bearer + `Origin/Referer: https://www.dofus-touch.com/` | 403 HTML |
| x_authorization | `X-Authorization: Bearer <guest token>` | 403 HTML |

## 3) dt-proxy/login related checks

| name | url | status | note |
|---|---|---:|---|
| dtproxy_login_config | `https://dt-proxy-production-login.ankama-games.com/config.json` | 200 | JSON config returned; contains asset/ui/analytics URLs, no auth ticket. |
| dtproxy_login_build_script_head | `https://dt-proxy-production-login.ankama-games.com/build/script.js` | 206 | Range `bytes=0-255` returned JS header; not an auth endpoint. |

No dt-proxy login/token endpoint was identified as a direct guest-ticket minting path.

## 4) Outcome

- **Guest token obtained:** yes, from `auth.ankama.com/token/create-guest` (200).
- **Guest credentials (login/password) in create-guest response:** no.
- **Haapi Api/CreateApiKey success:** no. In this run blocked by CloudFront 403 HTML; prior runs got 422 missing login.
- **Haapi Account/CreateToken ticket obtained:** no. Blocked by CloudFront 403 HTML in this run.
- **Game ticket obtained:** **no**.

## 5) Conclusions / next safe steps

1. `create-guest` is automatable but only yields a guest bearer token; it does not expose guest login/password.
2. The known credential-bearing path remains `authorize (WAF sensitive) -> code -> /token exchange -> guest_credentials/access_token`, then Haapi API key/token flow. This is not fully automatable in WAF-blocked environments.
3. Haapi probes from this environment are currently edge-blocked (403 HTML). Re-run `tools/guest_auth_flow.py` or `tools/auth_matrix.py` from an allowed network/IP before concluding endpoint semantics.
4. Do not brute force or attempt credential guessing. If a real session is manually captured, validate with `tools/auth_probe.py --from-session <session.json>` and keep secrets redacted/out of git.
