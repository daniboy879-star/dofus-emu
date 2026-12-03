# Ranked Next Steps

## P0 — Fix Egress (Unblocks Everything)

The CloudFront WAF blocks this datacenter IP on `auth.ankama.com`. No code change can fix this — it is an IP reputation block at the CDN edge.

1. **Switch to residential/mobile egress.** A phone hotspot on mobile data is the measured working fix (Windows `OAuthLoginForm.cs` confirms). Restart the whole session through that egress.
2. **Re-run the auth flow.** Once on a non-blocked IP, the Linux auth manager (`dynamic_auth_full.js`) will:
   - Create a guest token (200)
   - Navigate to the authorize URL (200)
   - Handle any WAF 202 challenge with re-navigate loop (up to 5 attempts, 4.5s delay)
   - Click CONTINUE buttons on `login-authorized` pages
   - Capture the `dofustouch://authorized?code=...` deep link or `code=` URL param
   - Exchange the code for an access token (host-side, with cookie replay)
   - Inject the code back into the game via `IonicDeeplink.fire()` / `__onDeepLinkCallback`

## P1 — Port Missing Windows OAuth Features to Linux

The Linux `desktop/Linux/` port lacks these Windows `OAuthLoginForm.cs` behaviors. Port them for correct operation:

| Feature | Windows File | Linux Equivalent | Status |
|---------|-------------|-----------------|--------|
| Persistent cookie profile (not per-popup) | `OAuthLoginForm.cs:196-201` | `LinuxClientWindow.cs:188-208` | Missing — uses xdg-open/chromium fresh profile |
| WAF 202 challenge detection + re-navigate | `OAuthLoginForm.cs:466-529` | None | Missing |
| CONTINUE button mimic on login-authorized | `OAuthLoginForm.cs:300-353` | None | Missing |
| dofustouch:// deep link interception | `OAuthLoginForm.cs:254-262` | `LinuxClientWindow.cs:156-166` | Partial — logs but doesn't dispatch |
| Copy auth cookies to parent session | `OAuthLoginForm.cs:678-711` | None | Missing |
| Host-side token exchange fallback | `OAuthLoginForm.cs:713-832` | None | Missing |
| CloudFront 403 block page with advice | `OAuthLoginForm.cs:558-658` | None | Missing |

## P2 — Run Dupe Tests T1–T6

Once auth is working, run the candidate tests in order:

1. **T1. Exchange desync** — Two accounts, cheap stackable item + small kamas. Accept both sides, drop socket mid-commit, replay `ExchangeLeaveMessage` with 0/50/200/800ms spacing, reorder accept vs. leave. PASS = item/kamas exists twice after both relogs.
2. **T2. HDV expiry refund** — List item with shortest duration, snapshot, expire during maintenance, snapshot. PASS = item in inventory AND back on HDV/refunded.
3. **T3. Achievement reward re-claim** — Claim reward, kill socket on ack, relog, claim again. Target: `AchievementFinished`, `AchievementRewardSuccess`, `AchievementList`.
4. **T4. NPC sell refund/rounding** — Sell stacks at rounding-prone prices, cancel mid-flow. Look for kamas credited without object consumed.
5. **T5. Shop/goultine delivery** — Capture HTTPS IAP flow end-to-end. Replay receipt/delivery ack. PASS = goods delivered twice for one purchase token.
6. **T6. Fight-state desync** — Stretch goal — spam spell casts/movement in one turn window, watch `SequenceStart`/`SequenceEnd`/`SequenceNumberRequest`.

## P3 — Hard Rules (from mission)

- Server is authority. Client showing wrong thing ≠ dupe. Every PASS needs full relog + second independent client.
- One variable per test. Snapshot before/after. Timestamp everything.
- Do not exceed ~5 msg/sec per account unless a test requires it.
- Stop and report if server rate-limits or kicks.
- Never leave duped items overnight — convert to clean kamas or move off-account.
- Inconclusive after 3 honest attempts → mark INCONCLUSIVE, move on. Do not pad the report.

## Files to Create/Run

```
node dynamic_auth_full.js <CDP_PAGE_URL>      # Run the auth flow (from non-blocked IP)
node harness.js                               # CDP harness for WS frame capture
```

Expected output after auth fix: `auth/guest_token.json` with access_token, then `decoded/<test>_<ts>.jsonl` transcripts per test.
