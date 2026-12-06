# Map-relationship crossing scorer

A learned re-ranker over the borders a map actually offers. It scores the
*relationship* between the map stood on, the map wanted and the border
considered — never map identity, because the live corpus covers only 20 distinct
maps and identity has nothing to generalise from.

## The chain

```
tools/build_map_relation_dataset.py     -> data/map_relations/{map_relations.npz,manifest.json}
kaggle/map_attention/dataset/           -> Kaggle dataset  tajdinenizar/dofusfarm-map-relations
kaggle/map_attention/train.py           -> Kaggle kernel   tajdinenizar/train-the-map-relationship-crossing-scorer
kaggle kernels output <slug> -p out     -> out/{map_attention.onnx,report.json}
tools/install_map_attention.py          -> models/map_attention.{onnx,json}
agent/map_attention.py                  -> runtime scorer
agent/planner.py                        -> _explore_call re-ranking + border outcome memory
```

## Rebuild and retrain

```bash
cd dofus-network
python tools/build_map_relation_dataset.py --graph-samples 40000

# push the dataset, then the kernel
kaggle datasets version -p kaggle/map_attention/dataset -m "rebuild"
kaggle kernels push -p kaggle/map_attention
kaggle kernels status tajdinenizar/train-the-map-relationship-crossing-scorer
kaggle kernels output tajdinenizar/train-the-map-relationship-crossing-scorer -p /tmp/out

# install (refuses a head that does not beat the outcome-memory baseline)
python tools/install_map_attention.py --from /tmp/out/out/map_attention.onnx \
    --report /tmp/out/out/report.json
python tools/install_map_attention.py --check
```

`train.py` also runs locally, which is how it was smoke-tested before the first
push:

```bash
python kaggle/map_attention/train.py --data data/map_relations --out /tmp/map_attn --epochs 2
```

## Reading the report

Two numbers, and only one of them may be acted on.

| field | meaning |
| --- | --- |
| `live.leave_map_out_auc` | **the number that counts.** Folds hold out whole maps, each fold trained from scratch. |
| `live.leave_map_out_auc_baseline` | outcome memory alone (`border_fail_rate`). The head must beat this. |
| `live.random_split_auc` | reported **only** to expose the proxy gap. Not a skill. |
| `graph.top1_on_a_shortest_route` | not a result. The graph label is exactly the supplied `reduces` feature (`label_recoverable_from_reduces_column` says so). |

Measured on the shipped artifact: leave-map-out **0.765** against a **0.693**
baseline, with a random-split figure of **0.987**. That 0.22 gap is what a
spurious feature is worth; see `docs/KNOWN_GAPS.md` G131.

## What the head may not do

It permutes the candidates it is handed and nothing else. A border the client
never reported cannot appear, a scene wider than the exported graph is refused
rather than truncated, and `_explore_call` applies it only as a tie-break inside
each tier of the deterministic preference — an unknown map still beats a known
one. Without a loadable artifact every entry point returns `None` and the
deterministic ordering stands, which is the normal state of a fresh checkout.
