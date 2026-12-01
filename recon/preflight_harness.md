# Preflight Harness Offline

- trajectory: `/home/sao/Documents/dofus-emu/dofus-network/trajectories/play_dofus-04.jsonl`
- logger_out: `/tmp/opencode/preflight_trajectory.jsonl`
- rows_read: 2000
- rows_parse_errors: 0
- message_frames_extracted: 516
- quest_advance_events: 13
- probes_opened: 13
- probes_closed/classified: 13
- select_action_calls: 196
- select_action_errors: 0
- ranker_called_with_disabled_true: 0
- logger_rows_written: 20
- logger_errors: 0
- verify_corpus_ok: True
- elapsed_s: 0.115

## Probe classifications

- {'decision_id': 'preflight-998', 'classification': 'objective_validated', 'frames': 4}
- {'decision_id': 'preflight-1485', 'classification': 'objective_validated', 'frames': 4}
- {'decision_id': 'preflight-1502', 'classification': 'objective_validated', 'frames': 11}
- {'decision_id': 'preflight-1585', 'classification': 'other', 'frames': 2, 'replaced_by': 1597}
- {'decision_id': 'preflight-1597', 'classification': 'objective_validated', 'frames': 3}
- {'decision_id': 'preflight-1609', 'classification': 'other', 'frames': 0, 'replaced_by': 1624}
- {'decision_id': 'preflight-1624', 'classification': 'other', 'frames': 0, 'replaced_by': 1634}
- {'decision_id': 'preflight-1634', 'classification': 'other', 'frames': 3, 'replaced_by': 1649}
- {'decision_id': 'preflight-1649', 'classification': 'other', 'frames': 2, 'replaced_by': 1669}
- {'decision_id': 'preflight-1669', 'classification': 'other', 'frames': 5, 'replaced_by': 1709}
- {'decision_id': 'preflight-1709', 'classification': 'other', 'frames': 6, 'replaced_by': 1753}
- {'decision_id': 'preflight-1753', 'classification': 'other', 'frames': 12}
- {'decision_id': 'preflight-1924', 'classification': 'other', 'frames': 9, 'final': True}

## select_action sources

- state_seeking_fallback: 196

## Errors / Notes

- note: stopped at max_rows=2000
- verify_lane_measured.ok: True

## Verdict

- overall: PASS
- probe_errors_count: 0

## Raw summary (JSON)

```json
{
  "trajectory": "/home/sao/Documents/dofus-emu/dofus-network/trajectories/play_dofus-04.jsonl",
  "rows_read": 2000,
  "rows_parse_errors": 0,
  "message_frames_extracted": 516,
  "quest_advance_events": 13,
  "probes_opened": 13,
  "probes_closed": 13,
  "probe_classifications": [
    {
      "decision_id": "preflight-998",
      "classification": "objective_validated",
      "frames": 4
    },
    {
      "decision_id": "preflight-1485",
      "classification": "objective_validated",
      "frames": 4
    },
    {
      "decision_id": "preflight-1502",
      "classification": "objective_validated",
      "frames": 11
    },
    {
      "decision_id": "preflight-1585",
      "classification": "other",
      "frames": 2,
      "replaced_by": 1597
    },
    {
      "decision_id": "preflight-1597",
      "classification": "objective_validated",
      "frames": 3
    },
    {
      "decision_id": "preflight-1609",
      "classification": "other",
      "frames": 0,
      "replaced_by": 1624
    },
    {
      "decision_id": "preflight-1624",
      "classification": "other",
      "frames": 0,
      "replaced_by": 1634
    },
    {
      "decision_id": "preflight-1634",
      "classification": "other",
      "frames": 3,
      "replaced_by": 1649
    },
    {
      "decision_id": "preflight-1649",
      "classification": "other",
      "frames": 2,
      "replaced_by": 1669
    },
    {
      "decision_id": "preflight-1669",
      "classification": "other",
      "frames": 5,
      "replaced_by": 1709
    },
    {
      "decision_id": "preflight-1709",
      "classification": "other",
      "frames": 6,
      "replaced_by": 1753
    },
    {
      "decision_id": "preflight-1753",
      "classification": "other",
      "frames": 12
    },
    {
      "decision_id": "preflight-1924",
      "classification": "other",
      "frames": 9,
      "final": true
    }
  ],
  "probe_errors": [],
  "select_action_calls": 196,
  "select_action_errors": [],
  "select_action_sources": {
    "state_seeking_fallback": 196
  },
  "logger_rows_written": 20,
  "logger_errors": [],
  "verify_corpus": {
    "path": "/tmp/opencode/preflight_trajectory.jsonl",
    "exists": true,
    "rows": 20,
    "parse_errors": [],
    "verify_lane_measured": {
      "lane": "measured",
      "ok": true,
      "errors": [],
      "warnings": [],
      "records": 20,
      "distinct_map_tool_buckets": 2,
      "provenance_counts": {
        "measured": 20
      },
      "pair_labels": {},
      "a_wins_rate": null
    },
    "allowed_tools_loaded": false,
    "ok": true,
    "missing_required": []
  },
  "notes": [
    "stopped at max_rows=2000"
  ],
  "ranker_called_with_disabled_true": 0,
  "elapsed_s": 0.115
}
```
