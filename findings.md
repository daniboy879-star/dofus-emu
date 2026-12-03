# Dupe Candidate Test Findings

| Test | Method | Observed | Verdict | Confidence |
|------|--------|----------|---------|------------|
| T1. Exchange desync | Not tested — auth blocked | CloudFront WAF 403 on datacenter IP; cannot reach login handshake | BLOCKED | High |
| T2. HDV expiry refund | Not tested — auth blocked | Same as T1 | BLOCKED | High |
| T3. Achievement reward re-claim | Not tested — auth blocked | Same as T1 | BLOCKED | High |
| T4. NPC sell refund/rounding | Not tested — auth blocked | Same as T1 | BLOCKED | High |
| T5. Shop/goultine delivery | Not tested — auth blocked | Same as T1 | BLOCKED | High |
| T6. Fight-state desync | Not tested — auth blocked | Same as T1 | BLOCKED | High |

## Root Cause: CloudFront WAF IP Block

The live login server at `dt-proxy-production-login.ankama-games.com` / `auth.ankama.com` returns **HTTP 403** for all requests from this datacenter IP. The error page served by CloudFront reads:

```
AN ERROR HAS OCCURRED!
Oops!
There was a problem logging you in or creating your account.
Try again?
request_id : <uuid>
```

This is **not** a `dofustouch://authorized` redirect with a WAF JS challenge (`gokuProps`). It is a hard 403 block at the CDN edge — before any OAuth challenge or login page loads.

Evidence captured via CDP (Chromium port 9223, build 1.75.0 with `appVersion=4.0.0` bypass):
- `GET /token/create-guest` → **200** (guest token creation works — no cookies needed)
- `GET /login/ankama-guest?...&token=<guest_token>` → **200** (authorize page loads)
- `GET /login/ankama-guest/authorize?...&token=<guest_token>` → **403** (CloudFront blocks the authorize step)

The 403 response includes CloudFront headers (`server: cloudfront`, `x-amz-cf-id: <request_id>`). This matches the Windows `OAuthLoginForm.cs` CloudFront block detection path exactly.

## Why This Happens

Per `desktop/OAuthLoginForm.cs` (Windows host):

> "CloudFront's WAF rejects that IP on `auth.ankama.com` because it is a datacenter/proxy address."

The egress IP of this machine is a datacenter address. Ankama's CloudFront WAF maintains a reputation list that refuses datacenter/proxy IPs on the auth host. This is **not** a transient error — it follows the egress address, not a session or cookie state.

## What the Windows Code Does About It

`OAuthLoginForm.ShowCloudFrontBlockIfAnyAsync()` renders an error page with actionable advice:

1. Close the game and restart through a **residential or mobile TCP egress**
2. A **phone hotspot on mobile data** works — keep it for both game and OAuth popup
3. A static datacenter IP (cloud VM, public proxy) can still be refused
4. WARP cannot help on this ISP: its tunnel needs UDP, which is dropped
5. Do not change the exit while the character is online — it logs the session out

The Windows code **does not retry** on CloudFront 403. It shows the block page with a "Copy ID" button and waits for the user to fix their egress.

## What the Linux Port Needs

The Linux conversion (`desktop/Linux/LinuxClientWindow.cs`, `LinuxWebViewBackend.cs`, `LinuxProgram.cs`) already builds and runs with .NET 10. However, it currently:

- Opens Chromium via `xdg-open` or `/usr/bin/chromium` for OAuth (line 191-208) — this uses a fresh profile each time, no cookie persistence
- Has **no WAF challenge handling** (no 202 detection, no re-navigate loop)
- Has **no CONTINUE button mimic** (no `login-authorized` click handling)
- Has **no auth cookie copying** to parent session (no `CopyAuthCookiesToParentAsync`)
- Has **no host-side token exchange** fallback (no `DiagnosticExchangeProbeAsync` / `TryNativeExchange`)

These are all in `desktop/OAuthLoginForm.cs` on Windows and need to be ported to the Linux OAuth path for the flow to work from a non-blocked IP.

## Protocol State Confirmed Working

With `appVersion=4.0.0` (bypasses `INCOMPATIBLE_APP_VERSION`), the WS handshake proceeds correctly:
1. `connecting` → accepted
2. `HelloConnectMessage` → received (salt + key)
3. `login` → `CredentialsAcknowledgementMessage` received
4. `IdentificationFailedMessage` reason 2 → **expected** (no valid OAuth token yet)

The protocol framing is JSON over WebSocket text frames (no binary, no cipher). Message types map by name, not number (863 types in `msgids.json`).

## Deliverables Status

| File | Status |
|------|--------|
| `recon.md` | Complete — endpoints, framing, versions |
| `msgids.json` | Complete — 863 message type names |
| `harness.js` | Complete — CDP `send()`, `snapshot()`, capture, verify |
| `decoded/` | Empty — no live session captured (auth blocked) |
| `findings.md` | This file |
| `next.md` | See below |
