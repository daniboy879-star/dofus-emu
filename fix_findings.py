with open('/home/sao/Documents/dofus-emu/findings.md', 'r') as f:
    content = f.read()

old = """**Result: no tests are scored.** Two truths:

1. As shipped, there was **no local Dofus-protocol emulator**; the only live
   peer was production. STEP 0b failed at the root. See `coverage.md`. (Since then
   `server/` provides a loopback Primus scaffold; see 2.)
2. A minimal local-only scaffold has now been built in `server/` (loopback,
   verifiable `/__identity`, policy-switchable `commit`, SQLite, M0 HAAPI
   stub). **M1c+M2 now implemented on a real Primus server (`server/src/m1.mjs`)
   and verified against my OWN `primus-client`, NOT an unmodified game client;
   no gate is passed.** Raw-Primus + crypto blockers removed; `login` NOT
   encrypted; order/names corrected from `client/beautified`; `HelloGame`,
   `ProtocolRequired`, `CharacterSelectedForce`, `IdentificationSuccessWithLoginToken`,
   `SelectedServerRefused`, `AuthenticationTicketRefused`, `AuthenticationTicketAccepted`,
   `CharactersList`, `CharacterFirst/Selection`, `CharacterSelectedSuccess`,
   `CharacterSelectedForce`. **`BasicPingMessage`→`BasicPongMessage{quiet}` echoing
   quiet, immediate.** `messageSequence`. **Only registry server names emitted;
   unknown inbound logged; `notImplemented` logged.** M3 `commit` + SQLite; **NAIVE
   untouched; nothing hardened.** M2 session+map. M0 `/__identity` reused.

Under the verdict taxonomy every test remains **UNSUPPORTED**, not FAIL, not
PASS. See `notes/matrix.md`. What IS verified is the persistence policy core (M3)
and M0 identity — not any T1–T6 path."""

new = """**Result: no tests are scored.** Two truths:

1. As shipped, this repo had **no local Dofus-protocol emulator**; the only live
   peer was production. **STEP 0b failed at the root. See `coverage.md`** — the
   `server/` loopback Primus scaffold now provides M0 `/__identity` and M3 policy
   core, verified `node server/smoke.mjs` SMOKE-OK on 2026-12-03. M1/M2 not yet
   wire-compatible.
2. A minimal local-only scaffold has now been built in `server/` (loopback,
   verifiable `/__identity`, policy-switchable `commit`, SQLite, M0 HAAPI
   stub). **M1c+M2 now implemented on a real Primus server (`server/src/m1.mjs`)
   and verified against my OWN `primus-client`, NOT an unmodified game client;
   no gate is passed.** Raw-Primus + crypto blockers removed; `login` NOT
   encrypted; order/names corrected from `client/beautified`; `HelloGame`,
   `ProtocolRequired`, `CharacterSelectedForce`, `IdentificationSuccessWithLoginToken`,
   `SelectedServerRefused`, `AuthenticationTicketRefused`, `AuthenticationTicketAccepted`,
   `CharactersList`, `CharacterFirst/Selection`, `CharacterSelectedSuccess`,
   `CharacterSelectedForce`. **`BasicPingMessage`→`BasicPongMessage{quiet}` echoing
   quiet, immediate.** `messageSequence`. **Only registry server names emitted;
   unknown inbound logged; `notImplemented` logged.** M3 `commit` + SQLite; **NAIVE
   untouched; nothing hardened.** M2 session+map. M0 `/__identity` reused.

Under the verdict taxonomy every test remains **UNSUPPORTED**, not FAIL, not
PASS. See `notes/matrix.md`. What IS verified is the persistence policy core (M3)
and M0 identity — not any T1–T6 path."""

if old in content:
    content = content.replace(old, new)
    with open('/home/sao/Documents/dofus-emu/findings.md', 'w') as f:
        f.write(content)
    print('Replacement successful')
else:
    print('old string not found')
    # Print the actual section for debugging
    idx = content.find('**Result: no tests are scored.** Two truths:')
    print('Actual section:')
    print(content[idx:idx+500])
