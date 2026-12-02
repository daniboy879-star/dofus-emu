# Python Profiling & Leak Analysis — dofus-network/

**Repo:** /home/sao/Documents/dofus-emu  
**Python:** 3.14.10  
**Source tree scanned:** dofus-network/**/*.py  
**Constraint honored:** no source files were modified.

---

## 1. Inventory

### benchmarks/ contents
`dofus-network/benchmarks/` contains **no `.py` scripts** — only JSON fixture/data files:

| File | Size |
|---|---|
| boss_archetypes.json | 1,296 B |
| duel_v4_0.json | 1,881 B |
| encounter_es_vs_ppo.json | 20,878 B |
| encounter_ppo_pbt_es.json | 26,968 B |
| encounter_v3_heldout_blend.json | 29,150 B |
| encounter_v3_heldout.json | 26,225 B |
| head_to_head.json | 10,265 B |
| normal_build_duel_v4_1.json | 5,124 B |

Conclusion: there are no executable benchmark scripts to run; benchmarks/ is a corpus of JSON encounter/duel fixtures.

### Requirements files & profiling packages

| requirements file | profiling packages listed? |
|---|---|
| dofus-network/requirements.txt | None (numpy==2.5.5, requests==2.34.2) |
| requirements.txt (root) | None (numpy, requests) |
| requirements-ai.txt | None (torch/transformers/jax/scipy/onnxruntime/etc. tier) |
| requirements-gate.txt | `psutil`, `pytest` (no memory_profiler/pyinstrument/line_profiler) |

### Installed profiling packages (python3 3.14.10)

| Package | Status |
|---|---|
| pytest | INSTALLED |
| psutil | INSTALLED |
| memory_profiler | NOT INSTALLED |
| pyinstrument | NOT INSTALLED |
| line_profiler | NOT INSTALLED |
| cProfile | stdlib (available, used) |

No third-party profiler is installed. Only the stdlib `cProfile` is available (and was used successfully below).

---

## 2. Static leak sweep (grep) — dofus-network/**/*.py

Pattern-by-pattern results (file:line examples):

### A. Module-level `defaultdict`/`list`/`dict` that only append (unbounded growth)
**Hits: 0 module-level.** All `defaultdict(list)`/`defaultdict(Counter)`/`defaultdict(lambda: …)` occurrences are *local* variables inside function bodies, not module-level, so they are re-created per call and not unbounded across the process lifetime. Examples (all function-local, not leaks):
- tools/build_mission_corpora.py:300 `by_decision = defaultdict(list)`
- tools/wsp_surgery.py:36 `grouped = defaultdict(list)`, :157 `groups = defaultdict(list)`
- tools/memory_ab.py:94 `objective_marks = defaultdict(list)`, :150 `arms = defaultdict(lambda: Arm(""))`
- ai/release_gate.py:247 `groups: Dict[str, List[Any]] = defaultdict(list)`

### B. `threading.Timer` / `asyncio.create_task` without store/cancel
**Hits: 0.** No matches for `threading.Timer` or `asyncio.create_task` anywhere in dofus-network/.

### C. `requests.Session` / `httpx.Client` / `aiohttp.ClientSession` created without `with` or `.close()`
**Hits: 2 creation sites (factory), 3 call sites that do not close.**

Only `requests.Session` is used (no `httpx`/`aiohttp`). Two `new_session()` factories create a session and return it without a context manager or `.close()`, and none of the callers close it:

- dofus-network/networkhealth/data.py:127 — `session = requests.Session()` inside `new_session()`; caller at data.py:182 `session = new_session()` never calls `.close()` / `with`.
- dofus-network/networkhealth/collectors/atlas.py:130 — `session = requests.Session()` inside `new_session()`; callers at atlas.py:402 `session = new_session()` and atlas.py:432 `worker_session = new_session()` never close.

A `grep` for `.close()` across the tree returned **no `session.close()`** in networkhealth/, so these connection pools (urllib3 PoolManager) and file descriptors are released only by garbage collection — **connection/FD leak candidate**.

### D. `@lru_cache` / `@cache` on unbounded inputs
**Hits: 0 unbounded.** Every `@lru_cache` carries an explicit bounded `maxsize`:
- knowledge/store.py:181 maxsize=512
- planning/kb.py:552 maxsize=1024
- combat/world_model.py:78 (maxsize=_DAMAGE_CACHE_SIZE), :336 (maxsize=_BUFF_CACHE_SIZE)
- combat/monster_mech.py:489 maxsize=MECHANICS_CACHE_ENTRIES
- combat/map_field.py:623 maxsize=MAP_CACHE_ENTRIES
- combat/battle_solver.py:289 (maxsize=LRU_CACHE_LINE, env-default 16384), :349 (maxsize=LRU_CACHE_PATH, env-default 4096)
- agent/knowledge_context.py:121 maxsize=4, :153 maxsize=4, :251 maxsize=2048
- agent/features.py:472 maxsize=8192
- agent/recorder.py:47 maxsize=1024

All are bounded; none grow without bound. `test_effect_id_hardcodes.py`/`test_combat_integrity.py` even assert these maxsizes.

### E. `while True:` / `while True` without async sleep (CPU spin leak)
**Hits: 0 async spin leaks (no async code exists).** A grep for `async def` returned **no matches**, so there is no asyncio event loop in dofus-network/ and therefore no async `while True` spin.

There are **21 synchronous `while True` loops**, all in scripts/tools/servers, and every sampled one is paired with `time.sleep(...)` or an explicit `break`, so none is a confirmed hot spin. Examples:
- agent/autopilot.py:1475, :1605, :3485, :3749
- agent/brain_daemon.py:354
- agent/jsonio.py:126, :127
- agent/executor.py:708
- tools/forever.py:412
- tools/watch_build_and_test.py:144
- tools/wake_login.py:87
- tools/collect_live_data.py:161
- networkhealth/sentinel.py:335
- networkhealth/bridge.py:203
- networkhealth/provenance.py:43
- combat/combat_ai_server.py:716
- data/harvest_monster_spells.py:122, :212

### F. `time.sleep(` blocking calls inside async functions (event-loop time leak)
**Hits: 0.** There are no `async def` functions at all, so there can be no blocking `time.sleep` inside an async function. There are ~50 `time.sleep(...)` calls, but all are in synchronous code (scripts/tools/servers), not an event loop.

### G. `open(` without `with` (file handle leak)
Confirmed bare `open()` calls not wrapped in `with`:

| File:line | Context | Severity |
|---|---|---|
| tools/export_goodfire_vector.py:24 | `rows = [json.loads(line) for line in open(train_path, "r", …)]` — handle not explicitly closed (freed by CPython refcount after comprehension, but not deterministic) | Low |
| planning/kb.py:93 | `self.handle = open(path, "rb")` — stored, mmap-backed read-only KB (intentional long-lived handle) | Low/intentional |
| planning/kb.py:219 | `self._handle = open(target, "rb")` — stored, mmap-backed array store (intentional long-lived handle) | Low/intentional |
| tools/mutate_cause_gate.py:3397 | `open(_SHADOW, "rb").read()` — inside `HOOK_CODE` string literal (code injected into another process), not executed here | N/A (string) |

All other `open(` occurrences in the tree are wrapped in `with … as handle:` (e.g. tools/memory_ab.py:49 then :52 `with handle:`; tools/market_log.py:126 then :129 `with handle:`). Note planning/kb.py holds mmap file handles for the object lifetime by design (read-only database), not a classic leak, but they are not released via a context manager.

### H. `gc.disable()` / `gc.collect()` misuse
- `gc.disable()`: **0 hits.**
- `gc.collect()`: only in **test** code — test_brain_daemon.py:342; tools/knowledge_index_probe.py:121,128,169,172,176,245,251. No product-code misuse.

### I. Global lists/dicts named `cache`, `buffer`, `history`, `queue` that never clear
**Hits: 0 module-level unbounded globals.** Module-level matches for `cache`/`buffer`/`history`/`queue` are either `lru_cache` imports/decorators or local variables inside functions (e.g. `history = []` inside kaggle kernel train functions; `self._cache` in combat/threat.py:440 which *is* explicitly cleared at threat.py:473). No bare module-level `cache = {}` / `buffer = []` / `history = []` / `queue = []` accumulating without clearing was found.

---

## 3. Runtime profiling

`python3 -m pytest dofus-network/ --collect-only` **collects successfully** (hundreds of test nodes across agent/, planning/, storage/, sim/, combat/, advisor/, networkhealth/, tools/…).

A quick, self-contained unit suite was run under `cProfile`:

```
Command: python3 -m cProfile -s cumulative -o /tmp/opencode/calibration.prof -m pytest dofus-network/agent/test_calibration.py -q -p no:cacheprovider
Result: 59 passed in 3.79 s (test wall time)
cProfile cumulative total: 9.089 s (4,984,789 function calls; includes pytest import/collection overhead)
```

Top cProfile cumulative entries were dominated by pytest/pluggy/importlib machinery (`builtins.exec` 9.099s, pluggy hook execution 7.845s, importlib `_find_and_load` 4.892s), i.e. framework overhead rather than application code. The suite itself is fast and deterministic. pyinstrument/line_profiler/memory_profiler could not be used (not installed). No test was run long enough to risk hanging; the chosen suite completes in seconds.

---

## 4. Existing benchmarks in dofus-network/benchmarks/

**None to run.** benchmarks/ holds only JSON fixtures (listed in section 1); there are no `.py` benchmark scripts, so no benchmark could be executed and no benchmark timing was recorded.

---

## 5. Top-5 suspected-leak list (marked "candidate")

| # | File:line | Pattern | Why it's a candidate |
|---|---|---|---|
| 1 | networkhealth/data.py:127 | `requests.Session()` without `with`/`.close()` | `new_session()` returns a session; caller data.py:182 never closes it → connection pool / FD leak |
| 2 | networkhealth/collectors/atlas.py:130 | `requests.Session()` without `with`/`.close()` | Same factory; callers atlas.py:402 and atlas.py:432 never close → connection pool / FD leak |
| 3 | tools/export_goodfire_vector.py:24 | bare `open(train_path, …)` | File handle not explicitly closed in a list comprehension (released by CPython refcount, not deterministic) |
| 4 | planning/kb.py:93 | `self.handle = open(path, "rb")` | mmap-backed handle held for object lifetime without `with` (intentional read-only DB, but not context-managed) |
| 5 | planning/kb.py:219 | `self._handle = open(target, "rb")` | mmap-backed handle held for object lifetime without `with` (intentional read-only DB, but not context-managed) |

**Note:** The two `requests.Session()` sites (#1, #2) are the strongest, most actionable leaks because they are repeated on every call and there is zero `.close()` anywhere in networkhealth/. The `open()` sites (#3–#5) are lower severity (CPython refcounts close #3 promptly; #4/#5 are deliberate long-lived mmap handles).

---

## Summary

- **benchmarks/**: JSON fixtures only, no runnable benchmark scripts.
- **Profiling tooling installed:** pytest, psutil only. memory_profiler/pyinstrument/line_profiler absent; stdlib cProfile used.
- **Static sweep:** no async code (`async def` = 0), so no `asyncio.create_task`/event-loop leaks; all `lru_cache` bounded; no `gc.disable()`; no module-level unbounded `cache`/`buffer`/`history`/`queue` globals. Real findings: two unclosed `requests.Session()` factories (networkhealth/data.py:127, networkhealth/collectors/atlas.py:130) and a few bare `open()` calls.
- **Runtime:** tests collect and run; 59-test calibration suite: 3.79s wall / 9.089s cProfile total.
- **Benchmarks run:** none available.
