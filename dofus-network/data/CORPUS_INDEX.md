# SFT / Transition Corpus Index (factual)

This file is a factual inventory for derived corpora under `dofus-network/data/`.
It exists to address G113.4 ("Eight generations of SFT corpus and no document says
which is current"). It does **not** declare a training-current corpus; pick the
generation deliberately and record the choice in the training/eval artifact.

Measured 2026-12-01 from filesystem contents in this workspace. File mtimes were all
2026-12-01 in this checkout and are not treated as generation dates.

## Tool SFT corpora

| Directory | Files (size bytes) | Notes |
|---|---|---|
| `tool_sft` | `stats.json` (503), `train.jsonl` (17,477,330), `val.jsonl` (1,940,778) | Earliest-named generation present. |
| `tool_sft_dagger` | `stats.json` (656), `train.jsonl` (15,363,514), `val.jsonl` (3,674,734) | DAgger-named generation. |
| `tool_sft_lowkamas` | `stats.json` (359), `train.jsonl` (5,515), `val.jsonl` (0) | Tiny/low-kamas slice; val empty. |
| `tool_sft_v2` | `stats.json` (658), `train.jsonl` (11,959,742), `val.jsonl` (1,628,732) | v2. |
| `tool_sft_v2b` | `stats.json` (638), `train.jsonl` (16,980,034), `val.jsonl` (4,001,097) | v2b. |
| `tool_sft_v3` | `stats.json` (658), `train.jsonl` (11,207,373), `val.jsonl` (2,577,792) | v3; stats show 21 tools, 19,686 rows (15,967 train / 3,719 val), score_mode=rate, behavior=teacher. |
| `tool_sft_v3_dagger` | `train.jsonl` (40,446,056), `val.jsonl` (5,857,371) | Largest by file size; no `stats.json` present. G113.4 measured 57,976 rows total and tool distribution (quest.advance 19,673, nav.goto 14,051, fight.join 12,564, farm.start 8,168). |

## Core SFT corpora

| Directory | Files (size bytes) | Notes |
|---|---|---|
| `core_sft_v3` | `tokenizer.json` (1,081,850), `train.jsonl` (4,960,572), `val.jsonl` (1,999,021) | v3. |
| `core_sft_v4` | `gold.jsonl` (7,053), `stats.json` (2,842), `tokenizer.json` (258,848), `train.jsonl` (3,207,528), `val.jsonl` (438,307), `val_indist.jsonl` (117,106) | v4; stats record inputs including core_sft_v3 and trajectories/synthetic_quests.jsonl, vocab_size 4096, train 22,034 / val 3,073 / val_indist 800 / gold 71. |

## Transition corpora

| Directory | Files (size bytes) | Notes |
|---|---|---|
| `transitions` | `manifest.json` (5,806), `test.jsonl` (2,715,407), `train.jsonl` (15,624,040), `val.jsonl` (2,562,351) | Base transitions. |
| `transitions_clean` | `manifest.json` (13,906), `quarantine.jsonl` (19,220,085), `test.jsonl` (1,181,545), `train.jsonl` (1,323,406), `val.jsonl` (483,253) | Cleaned/quarantined variant. |
| `transitions_temporal` | `manifest.json` (5,851), `test.jsonl` (2,239,828), `train.jsonl` (18,125,592), `val.jsonl` (897,352) | Temporal split variant. |
| `transitions_v2` | `manifest.json` (5,852), `test.jsonl` (2,420,318), `train.jsonl` (16,461,085), `val.jsonl` (2,381,369) | v2. |

## Caveats

- Presence/parsing is not evidence of suitability; generations may differ in schema,
  label policy, source logs, and decontamination.
- Before training, record: corpus path, git commit, row counts, tool/label
  distribution, split policy, and any decontamination/filtering.
- `tool_sft_v3_dagger` has no `stats.json`; regenerate or inspect before use.
