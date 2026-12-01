# Gate 3 Measured Capture Runbook

Executable runbook for Gate 3 (farm bit positive control, combat control, pilot/scale measured capture). This is a live-capture gate; commands below are the repo-side checks/stamps/validators.

## Safety / session handling

- Ticket TTL is short/single-use. Capture on host network, or pass a fresh session immediately before use.
- `recon/session.json` is gitignored. Keep it local only: `chmod 600 recon/session.json`.
- Never log raw tickets/keys. Redact in notes, logs, and artifacts.
- Do not commit session artifacts containing secrets.

## Prerequisites

- Runtime capture config: `ranker_disabled=True`, state seeker + predicates enabled.
- Measured instrumentation active: `QuestAdvanceProbe` + `MeasuredTrajectoryLogger`.
- DBs present: `recon/static/world.db`, `recon/static/quest.db`, `text.db`, `recon/static/items.db`.
- Inputs present: `recon/farm_control_candidates.json`, `recon/cell_bits.json`, `recon/session.template.json`.

Quick checks:

```bash
python3 tools/measured_readiness.py
python3 tools/gate3_capture.py check --session recon/session.json
# If your runtime exports it, the helper can see it:
RANKER_DISABLED=1 python3 tools/gate3_capture.py check --session recon/session.json
```

## Session verification

Create a local session file from the template shape (do not commit it), then verify:

```bash
cp recon/session.template.json recon/session.json
# edit recon/session.json with fresh address/port/ticket/_access/build
chmod 600 recon/session.json
python3 tools/auth_probe.py --from-session recon/session.json
```

`auth_probe.py --from-session` redacts ticket/_access in output. If WS connect is skipped due missing dep, the JSON shape check still confirms required fields.

## Step A — Farm bit positive control

Goal: confirm a real harvest/collect interactive on a cell with `l & 32 != 0`, then stamp evidence.

1. Pick a candidate from `recon/farm_control_candidates.json` and move the character onto that map.
2. Capture `MapComplementaryInformationsDataMessage` for that map. Find an interactive element on a cell whose map cell `l` has bit 32 set (`l & 32 != 0`) and whose enabled skills include a harvest/collect skill.
3. Record evidence: `map_id`, `cell_id`, `l`, `elementId`, `skillIds`, session/build/source.
4. Stamp the evidence (idempotent, refuses if `l&32==0`):

```bash
python3 tools/stamp_farm_bit.py \
  --map-id <MAP_ID> \
  --cell-id <CELL_ID> \
  --l <L> \
  --element-id <ELEMENT_ID> \
  --skill-ids <SKILL_ID_1>,<SKILL_ID_2> \
  --session-id <SESSION_ID> \
  --build <BUILD> \
  --source MapComplementaryInformationsDataMessage \
  --evidence "interactive element with enabled harvest/collect skill observed"
```

5. Confirm stamp:

```bash
python3 - <<'PY'
import json, sqlite3
cb=json.load(open('recon/cell_bits.json'))
f=cb['farm_positive_control']
print('confirmed=', f['confirmed'], 'map_id=', f.get('map_id'), 'cell_id=', f.get('cell_id'), 'l=', f.get('l'))
con=sqlite3.connect('recon/static/world.db')
print('farm_bit_verified=', con.execute("SELECT value FROM _meta WHERE key='farm_bit_verified'").fetchone())
con.close()
PY
```

Expected: `farm_positive_control.confirmed=true` and `_meta.farm_bit_verified="true"`.

## Step B — Combat control

Goal: one complete non-vacuous PvE fight, clean combat shadow validation.

1. Capture one complete PvE fight as a turn/decision JSONL compatible with `tools/validate_combat_shadow.py` (legacy turn rows or capture fight bundle; header/meta rows allowed).
2. Validate:

```bash
python3 tools/validate_combat_shadow.py <fight_turns.jsonl>
```

Pass criteria:
- Actor resolution >= 90% (0 null actors in practice; validator fails below 90%).
- Pass-only rate < 50%.
- No unknown tool names (when `agent.features.TOOLS` is available).

## Step C — Pilot then scale

### Pilot (100-200 decisions)

Run measured capture with ranker disabled, state seeker + predicates, `QuestAdvanceProbe`, and `MeasuredTrajectoryLogger`. After 100-200 decisions, validate:

```bash
python3 tools/gate3_capture.py validate-pilot --records <measured_decisions.jsonl> --json
python3 tools/verify_corpus.py --lane measured --records <measured_decisions.jsonl>
```

Pilot pass criteria:
- 100-200 decisions captured (or >=100 for the first checkpoint).
- `quest.advance` unresolved < 20% (QuestAdvanceProbe classifications `other/no_reply/unresolved`).
- `farm.start` + `fight.join` moved >= 10.
- `verify_corpus --lane measured` reports 0 errors.

If you have an explicit validation split file, pass it for val-map accounting:

```bash
python3 tools/gate3_capture.py validate-pilot \
  --records <measured_all.jsonl> \
  --val-records <measured_val.jsonl> --json
```

### Scale targets

Continue capture until:

- >= 200 `farm.start`
- >= 200 `fight.join`
- >= 500 `quest.advance`
- >= 20 distinct val maps

Use the same validator:

```bash
python3 tools/gate3_capture.py validate-pilot --records <measured_all.jsonl> --val-records <measured_val.jsonl> --json
python3 tools/verify_corpus.py --lane measured --records <measured_all.jsonl>
```

## Session bundle hygiene (if using capture bundles)

For `recon/sessions/<session_id>/` bundles, run:

```bash
python3 tools/check_session_bundle.py recon/sessions/<session_id>
```

Bundle checks include required files, seq monotonicity, frame_range sanity, no unattributed `quest.advance`, unknown tools, partial-capture open window guard, and farm-control candidate warning.

## Artifacts / evidence to keep

- Stamp output JSON from `tools/stamp_farm_bit.py`.
- `validate_combat_shadow.py` output/table for the combat control fight.
- `verify_corpus.py --lane measured` JSON report.
- `tools/gate3_capture.py validate-pilot --json` report for pilot and scale checkpoints.
- Redacted session metadata only; never raw ticket/_access.
