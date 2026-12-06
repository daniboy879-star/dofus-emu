# Map-relationship crossing scorer

A learned re-ranker over the borders a map actually offers. It scores the
*relationship* between the map stood on, the map wanted and the border
considered — never map identity, because the live corpus covers only 20 distinct
maps and identity has nothing to generalise from.

**Hybrid, not fixed weights.** The offline GPU budget buys a frozen trunk (the
set-attention encoder). The live head is *not* baked into the ONNX graph: its
trained weights ship as an initialisation and are re-implemented in numpy as a
test-time-training state (`agent/ttt_head.py`), updated online from each
border's outcome. The update is a rank-1 outer product on a short vector —
latency-bound, not throughput-bound — which is why the adaptive half runs on the
CPU and the frozen half on the GPU.

## The chain

```
tools/build_map_relation_dataset.py     -> data/map_relations/{map_relations.npz,manifest.json}
kaggle/map_attention/dataset/           -> Kaggle dataset  tajdinenizar/dofusfarm-map-relations
kaggle/map_attention/train.py           -> Kaggle kernel   tajdinenizar/train-the-map-relationship-crossing-scorer
kaggle kernels output <slug> -p out     -> out/{map_attention.onnx,ttt_head.json,report.json}
tools/install_map_attention.py          -> models/map_attention.{onnx,json} + map_attention_head.json
agent/map_attention.py                  -> trunk inference + adapting head
agent/ttt_head.py                       -> the online learner (mirrored here; the gate pins it)
agent/planner.py                        -> _explore_call re-ranking + border outcome memory
```

`ttt_head.py` in this directory is a byte-identical mirror of `agent/ttt_head.py`
so the kernel can import it. A regression check fails if the two ever differ.

## Rebuild and retrain

```bash
cd dofus-network
python tools/build_map_relation_dataset.py --graph-samples 40000

# push the dataset, then the kernel (GPU enabled)
kaggle datasets version -p kaggle/map_attention/dataset -m "rebuild"
kaggle kernels push -p kaggle/map_attention
kaggle kernels status tajdinenizar/train-the-map-relationship-crossing-scorer
kaggle kernels output tajdinenizar/train-the-map-relationship-crossing-scorer -p /tmp/out

# install (refuses a head that loses to the baseline, or an adapter that loses
# to its own frozen weights)
python tools/install_map_attention.py --from /tmp/out/out/map_attention.onnx \
    --report /tmp/out/out/report.json
python tools/install_map_attention.py --check
```

`train.py` also runs locally, which is how it was smoke-tested before the first
push:

```bash
python kaggle/map_attention/train.py --data data/map_relations --out /tmp/map_attn \
    --epochs 2 --hidden 64 --layers 2 --heads 4
```

## Reading the report

| field | meaning |
| --- | --- |
| `live.leave_map_out_auc` | the frozen head on held-out maps. Folds retrain trunk and head. |
| `live.leave_map_out_auc_baseline` | outcome memory alone (`border_fail_rate`). Must be beaten. |
| `live.random_split_auc` | reported **only** to expose the proxy gap. Not a skill. |
| `ttt.ttt_auc` | the adapting head, prequential: score, then learn. |
| `ttt.frozen_auc` | the same folds with the head frozen. |
| `ttt.pooled_auc_for_reference_only` | pooled across folds. **Not comparable** — it mixes five models' logit scales. |
| `graph.top1_on_a_shortest_route` | not a result. The label is exactly the supplied `reduces` feature. |

The earlier dataset (feature hash `a2e4001a2fca009e`) measured distances in
the reverse direction on one-way routes. Its scores below are historical.
Retrain and evaluate on the corrected dataset before reporting new scores.

Measured on that earlier artifact: leave-map-out **0.765** against a **0.693**
baseline, with a random-split figure of **0.987**; adapting **0.768** against
**0.715** frozen. The 0.22 random-split gap is what a spurious feature is worth;
see `docs/KNOWN_GAPS.md` G131.

## What the head may not do

It permutes the candidates it is handed and nothing else. A border the client
never reported cannot appear, a scene wider than the exported graph is refused
rather than truncated, and `_explore_call` applies it only as a tie-break inside
each tier of the deterministic preference — an unknown map still beats a known
one. Without a loadable artifact every entry point returns `None` and the
deterministic ordering stands, which is the normal state of a fresh checkout.

The adaptation is bounded on purpose: a single step cannot move the joint `(w, b)`
further than `step_cap`, total movement from the trained initialisation cannot
exceed `drift_cap`, and a run whose recent loss degrades is rolled back to the
last good snapshot. A diverged head would be a worse planner than no head.

