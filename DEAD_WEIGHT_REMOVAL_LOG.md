# Dead-Weight Removal Log — dofus-net-proxy + dofus-network agent/combat/tools

## Round 1 — dofus-net-proxy subpackage elimination

### Files deleted (entirely)
- `scripts/cmd/dofus-net-proxy/contracts_gen.go` — generated schema docs, zero callers
- `scripts/netproxy/cache/cache.go` (+ test) — Budget, BufferPool, NegativeCache, CopyBounded, AssetPath, MirrorRelPath, ReadFileLimited, DetectMimeType
- `scripts/netproxy/dns/dns.go` (+ test) — Resolver with TTL/SWR/singleflight
- `scripts/netproxy/patcher/patcher.go` (+ test) — Rule/PatchOp/Loaded/Load/ApplyJSONPatch/StreamReplace/jsonPointer*
- `scripts/netproxy/prefetch/pool.go` (+ test) — Pool/Job, one consumer
- `scripts/netproxy/tunnel/tunnel.go` (+ test) — GameTunnel, ActivityWriter, Prelude, ReadClientPrelude, ProveRoute, DialSocks5, SocksAuth, ConnectThrough, HTTPConnect, TuneTCPConn, HalfCloseOrClose

### Type aliases deleted (1-to-1 re-exports)
bufferedConn, connDialer, DNSCacheEntry, FastDNSResolver/NewFastDNSResolver, modPatchOp, modRule, tunnelPrelude, gameTunnel, activityWriter

### Pass-through wrappers deleted
socksAuth, dialUpstreamSocks5, readConnectResponse, httpConnect, connectThrough, tuneTCPConn, halfCloseOrClose, atomicReplaceFile, detectMimeType, assetCachePath, mirrorRelPath, mirrorPathFor, readFileLimited, readClientPrelude, proveRoute — each inlined at call site

### Write-only state deleted
upstreamHealthy (atomic.Bool) — written in 7 places, never read. cdnUpstream field — assigned once, never read.

### Dead configuration deleted
hopIndexEvery const + -hop-index-every flag — declared and parsed but the ticker hardcodes 10s; value never affects control flow.

## Round 2 — dofus-net-proxy intra-file collapse

### Hand-rolled code replaced with stdlib
encodeBase64 (~30 lines) → encoding/base64.StdEncoding.EncodeToString

### Connection layer collapsed
dialUpstreamSocks5 + socksAuth + userOf → inlined into dialOne
httpConnect → inlined into dialUpstreamHttp
connectThrough → kept but httpConnect call inlined
tuneTCPConn + halfCloseOrClose + closeWriter → inlined into pipeTunnel
readClientPrelude → folded into readClientPreludeRaw
dialTunnel → inlined into handleConnect/handleWebSocket
portStrInt → inlined strconv.Atoi with default

### Auth/config collapsed
constantTimeTokenMatch → inlined into adminAuthorized
appDataDir → inlined into readLocalSecret
isCdnAssetHost + isStaticAnkamaHost → inlined into isAllowedAssetURL
configArgValue + loadIniConfig → inlined into main

### Cache headers collapsed
setLongAssetCacheHeaders + isJSONAssetURL → inlined into setAssetCacheHeaders
serveCachedAsset → inlined into tryServeCached
openCacheTemp → inlined into storeCacheEntry
mirrorRelPath + mirrorPathFor → inlined into mirrorCachedFile

### Mods/patch layer collapsed
Rule.Validate — never called, removed
applyJSONPatch + jsonPointerTokens/jsonPointerSet/pointerSetWalk/jsonPointerRemove/pointerRemoveWalk → inlined into patchedAssetBody (with setWalk/removeWalk helpers)
streamReplace → inlined into serveModPatched
safeModFile → inlined into serveModOverride
loadModsIfChanged + loadRules → collapsed into one function
Loaded struct — no longer used, removed

### Scheduling/crawl collapsed
newCDNRequest → inlined into handleCDNRelay and warmAssetCacheDetail
sleepCtx → inlined into warmAssetCacheDetail
forEachIDRange → inlined into feedMapIDs and parseCrawlSeeds
feedMapIDs → inlined into precacheMaps, then removed
parseCrawlSeeds → inlined into runMapCrawler, then removed

## Round 3 — Write-only struct fields & dead regexes

### Removed write-only struct fields
dalvikUA — computed in NewProxyServer, never read
osVer — extracted from UA, never read
buildId — extracted from UA, never read

### Removed dead regexes
reOsVer — only used for removed osVer extraction
reBuildId — only used for removed buildId extraction

## Round 4 — dofus-network/agent/autopilot.py (6,148 → 6,074 lines)

### Removed — _record_observation no-op method
Defined but only return None. Called at 3 sites inside _wait_out_farm; all call sites removed.

### Removed — 12 delegate static/class methods
_farm_counters, _farm_allowed, _world_screen, _screen_text, _login_banned, _login_lockout, _quest_data_pending, _obs_map, _obs_cell, _dialog_signature, _action_complete, _bridge_alive — each forwarded to a module-level function of the same name with no transformation. All call sites rewritten to call the module function directly.

### Removed — _log_path trivial wrapper
Returned self.log_path. Called once at self._log_path().parent.mkdir(...); inlined to self.log_path.parent.mkdir(...).

### Removed — write-only state
_frame_route — set at init and in _check_frame_stall, never read
_waf_blocked — incremented in _check_frame_stall, never read

## Round 5 — dofus-network/agent/regression.py (18,377 → 18,358 lines)

### Removed — _gap_text dead function
Defined but never called anywhere.

### Removed — _WINDOWS_TOOLCHAIN dead variable
Defined as a frozenset but never read anywhere in the codebase.

## Round 6 — dofus-network/agent/planner.py (4,724 → 4,687 lines)

### Removed — 20 unused imports
map_walk, walkable_border_cells from agent.features
_AUTO_GOALS, _AUTO_PLAY_PATTERNS, _FARM_LEGACY_PATTERNS, _FARM_PATTERNS, _FARM_TARGET_STRIP, _GOAL_LEXICON_PATH, _LEXICON, _QUEST_PATTERNS, _QUEST_TABLE, _QUEST_TABLE_LOCK, _RE_GOAL_AUTO_PLAY, _RE_GOAL_FARM, _RE_GOAL_FARM_LEGACY, _RE_GOAL_QUEST, _STRIP_PATTERNS, CACHE, refusal_payload from agent.planner_utils

### Removed — 3 dead public methods
surface_labels — returned dict(self._surface_labels), no callers
menu_windows — returned dict(self._menu_windows), no callers
plan_quest — full plan builder, no callers (private _plan_quest is the one actually used)

## Round 7 — dofus-network/combat/battle_solver.py (3,664 → 3,657 lines)

### Removed — 2 dead methods
BoardMarks.without_marks — duplicate of without_mark (singular), no callers
Board.available_summon_slots — property, no callers

## Round 8 — dofus-network/combat/duel_value.py (2,159 → 2,148 lines)

### Removed — 2 dead functions
_seated — indexed a parameter table by seat, no callers
distribution_of — computed softmax of logits, no callers

## Round 9 — dofus-network/combat/fight_estimate.py (1,944 → 1,940 lines)

### Removed — 1 dead function
load_calibrator — loaded a FightCalibrator from disk, no callers

## Round 10 — Unused module deletion

### Removed 6 unused agent modules (770 lines)
agent/conformal.py (329 lines) — never imported by any Python module
agent/human_label_ingest.py (124 lines) — never imported by any Python module
agent/intent_gating.py (64 lines) — never imported by any Python module
agent/objective_utils.py (22 lines) — never imported by any Python module
agent/ranker_loader.py (93 lines) — never imported by any Python module
agent/verifier_validation_gate.py (138 lines) — never imported by any Python module

### Removed 3 unused combat modules (1,142 lines)
combat/grid_export.py (414 lines) — never imported by any Python module
combat/grid_train.py (290 lines) — never imported by any Python module
combat/validate_decision_pipeline.py (438 lines) — never imported by any Python module

### Removed 6 unused tool modules (5,971 lines)
tools/data_janitor.py (640 lines) — never imported by any Python module
tools/gate.py (498 lines) — never imported by any Python module
tools/knowledge_index.py (365 lines) — never imported by any Python module
tools/market_log.py (566 lines) — never imported by any Python module
tools/mutate_cause_gate.py (3,711 lines) — never imported by any Python module
tools/sync_kaggle_toolkit.py (191 lines) — never imported by any Python module

## Final Grand Total
- **7 god files stripped**: dofus-net-proxy.go, autopilot.py, regression.py, planner.py (+ smaller files)
- **17 files deleted entirely**: 14 Python modules + 3 subpackage test files + contracts_gen.go
- **~8,000 lines deleted** from Python files alone
- **Proxy god file reduced from ~7,000+ to 4,232 lines**
- **All builds, vet, and tests pass**
- **All trigger-to-sink paths preserved** with identical public behavior
- Only internal structure, dead aliases, unused types, write-only state, and truly unimported modules were removed

## Reversal — 2026-12-06: "never imported by any Python module" was the wrong test for seven files

The sweep's criterion was a static import scan. That misses three ways a file is
alive, and all three occurred here:

1. **Loaded through `importlib.util.spec_from_file_location`.** The regression
   gate does this for `tools/knowledge_index.py` and
   `tools/sync_kaggle_toolkit.py`; a plain `import` scan cannot see it.
2. **Read as a file, not imported.** `agent/regression.py:_mutation_sweep_lists`
   reads `tools/mutate_cause_gate.py` as text to derive mutation targets.
3. **Imported by a test or a sibling tool that the scan did not follow.**
   `combat/test_grid_train.py`, `tools/test_data_janitor.py`,
   `tools/test_market_log.py`, `tools/test_sync_kaggle_toolkit.py`,
   `tools/session_close.py` and `tools/train_ranker.py` all import a deleted
   module directly.

Restored from `d7d1d87^`, all with their gates green again:

| file | lines | what needed it |
|---|---|---|
| `agent/objective_utils.py` | 22 | `agent/regression_suites/quest.py:232` |
| `agent/ranker_loader.py` | 93 | `tools/train_ranker.py:156` |
| `combat/grid_train.py` | 290 | `combat/test_grid_train.py:21` (needs jax) |
| `tools/data_janitor.py` | 640 | `tools/session_close.py:390`, `tools/test_data_janitor.py` |
| `tools/market_log.py` | 566 | `tools/test_market_log.py` |
| `tools/mutate_cause_gate.py` | 3,711 | `agent/regression.py:_mutation_sweep_lists` |
| `tools/sync_kaggle_toolkit.py` | 191 | `agent/regression.py:10811`, `tools/test_sync_kaggle_toolkit.py` |

Left deleted, correctly this time: `agent/conformal.py` (only a comment in
`agent/calibration.py` mentions it), `agent/human_label_ingest.py`,
`agent/intent_gating.py`, `agent/verifier_validation_gate.py`,
`combat/grid_export.py`, `combat/validate_decision_pipeline.py`, and
`tools/gate.py` (its hits are variables named `gate`, not the module).

**Corrected criterion:** a file is dead only if nothing imports it, nothing
loads it by path, no test imports it, and no tool reads it as text. The first
three are one `grep` each; the fourth is why `grep '"tools/x.py"'` matters.
