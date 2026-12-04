# matrix.md — test × policy, reload-truth

**Nothing is scored.** The M0/M1/M2/M3 gates were not all passed (see
`server/README.md`, `coverage.md`). The scaffold is real and M3 is verified,
but the server is not wire-compatible and no client reached a local game
session, so no cell was executed. Empty cells are **not** FAIL. Verdict key:
`PASS` / `FAIL` / `UNSUPPORTED` / `HARNESS-ERROR` / `INCONCLUSIVE`.

Every transcript line would carry `policy`. No transcripts exist for scored
cells. `not-run` ≠ `FAIL`.

| Test | NAIVE | ORDERED | MUTEX | reload-survived |
|------|-------|---------|-------|-----------------|
| T1 exchange desync (a drop receiver mid-commit) | not-run (M1 gate) | not-run | not-run | n/a |
| T1 exchange desync (b double `ExchangeLeave` 0/50/200/800ms) | not-run | not-run | not-run | n/a |
| T1 exchange desync (c reorder accept vs leave) | not-run | not-run | not-run | n/a |
| T1 exchange desync (d `ExchangeAccept` from non-initiator) | not-run | not-run | not-run | n/a |
| T2 HDV expiry refund (shortest duration → expiry) | not-run | not-run | not-run | n/a |
| T3 achievement re-claim (kill socket on ack → reconnect → claim) | not-run | not-run | not-run | n/a |
| T4 NPC sell / rounding (rounding-sensitive stacks, cancel mid-flow) | not-run | not-run | not-run | n/a |
| T5 shop / goultine | UNSUPPORTED (no IAP validator; would not fake one) | UNSUPPORTED | UNSUPPORTED | n/a |
| T6 fight-state desync (spam cast/move in one turn window) | not-run | not-run | not-run | n/a |

## What IS verified (not test cells)

- M3 policy core on a trivial path (`server/smoke.mjs`, `SMOKE-OK`):
  NAIVE lost update (final 1 of 8 concurrent +1) vs ORDERED=8 / MUTEX=8;
  MUTEX idempotency on `msgid`; persistence across reopen. Independent of any
  T1–T6 path. `POST /__commit`.
- M0 `/__identity`, policy toggle, SQLite dump, loopback bind, self-signed
  `CN=localhost` + local CA, minimal HAAPI stub. `harness.js assert-identity` ok.
- Authoritative `msgids.json` (843, wire-name ids; sha256 `bba04558…`).
- Not-run ≠ FAIL.

## What would fill a cell

M0 gate → M1 gate → M2 gate (client really playable on the local server) →
M4 path implemented → client sequences from T1–T6 run under NAIVE, ORDERED,
MUTEX → reload-truth (reconnect + re-read SQLite, AND second independent
client) → PASS only if duplicate survives reconnect in **both** clients'
post-reload state. Record `policy` on every transcript line.