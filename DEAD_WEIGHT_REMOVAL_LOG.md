# Dead-Weight Removal Log — dofus-net-proxy (scripts/cmd/dofus-net-proxy + scripts/netproxy)

## Round 1 — Subpackage elimination

### Files deleted (entirely)
- `scripts/cmd/dofus-net-proxy/contracts_gen.go` — `BridgeDirectiveDocument`, `BridgeHealthDocument`, `ToolCallDocument` + all Parse/Validate/Encode. Zero callers.
- `scripts/netproxy/cache/cache.go` (+ test) — `Budget`, `BufferPool`, `NegativeCache`, `CopyBounded`, `AssetPath`, `MirrorRelPath`, `MirrorPathFor`, `ReadFileLimited`, `DetectMimeType`. Single consumer.
- `scripts/netproxy/dns/dns.go` (+ test) — `Resolver` with TTL/SWR/singleflight. One implementation.
- `scripts/netproxy/patcher/patcher.go` (+ test) — `Rule`/`PatchOp`/`Loaded`/`Load`/`ApplyJSONPatch`/`StreamReplace`/`jsonPointer*`. Only used by this proxy.
- `scripts/netproxy/prefetch/pool.go` (+ test) — `Pool`/`Job`, one consumer (`scheduleMapPrefetch`).
- `scripts/netproxy/tunnel/tunnel.go` (+ test) — `GameTunnel`, `ActivityWriter`, `Prelude`, `ReadClientPrelude`, `ProveRoute`, `DialSocks5`, `SocksAuth`, `ConnectThrough`, `HTTPConnect`, `TuneTCPConn`, `HalfCloseOrClose`. Single-implementation primitives.

### Type aliases deleted (1-to-1 re-exports)
`bufferedConn`, `connDialer`, `DNSCacheEntry`, `FastDNSResolver`/`NewFastDNSResolver`, `modPatchOp`, `modRule`, `tunnelPrelude`, `gameTunnel`, `activityWriter`.

### Pass-through wrappers deleted
`socksAuth`, `dialUpstreamSocks5`, `readConnectResponse`, `httpConnect`, `connectThrough`, `tuneTCPConn`, `halfCloseOrClose`, `atomicReplaceFile`, `detectMimeType`, `assetCachePath`, `mirrorRelPath`, `mirrorPathFor`, `readFileLimited`, `readClientPrelude`, `proveRoute` — each inlined at call site.

### Write-only state deleted
`upstreamHealthy` (`atomic.Bool`) — written in 7 places, never read. `cdnUpstream` field — assigned once, never read.

### Dead configuration deleted
`hopIndexEvery` const + `-hop-index-every` flag — declared and parsed but the ticker hardcodes 10s; value never affects control flow.

## Round 2 — Intra-file collapse

### Hand-rolled code replaced with stdlib
- `encodeBase64` (~30 lines) → `encoding/base64.StdEncoding.EncodeToString` (1 call)

### Connection layer collapsed
- `dialUpstreamSocks5` + `socksAuth` + `userOf` → inlined into `dialOne`
- `httpConnect` → inlined into `dialUpstreamHttp`
- `connectThrough` → kept but `httpConnect` call inlined
- `tuneTCPConn` + `halfCloseOrClose` + `closeWriter` → inlined into `pipeTunnel`
- `readClientPrelude` → folded into `readClientPreludeRaw`
- `dialTunnel` → inlined into `handleConnect`/`handleWebSocket`
- `portStrInt` → inlined `strconv.Atoi` with default

### Auth/config collapsed
- `constantTimeTokenMatch` → inlined into `adminAuthorized`
- `appDataDir` → inlined into `readLocalSecret`
- `isCdnAssetHost` + `isStaticAnkamaHost` → inlined into `isAllowedAssetURL`
- `configArgValue` + `loadIniConfig` → inlined into `main`

### Cache headers collapsed
- `setLongAssetCacheHeaders` + `isJSONAssetURL` → inlined into `setAssetCacheHeaders`
- `serveCachedAsset` → inlined into `tryServeCached`
- `openCacheTemp` → inlined into `storeCacheEntry`
- `mirrorRelPath` + `mirrorPathFor` → inlined into `mirrorCachedFile`

### Mods/patch layer collapsed
- `Rule.Validate` — never called, removed
- `applyJSONPatch` + `jsonPointerTokens`/`jsonPointerSet`/`pointerSetWalk`/`jsonPointerRemove`/`pointerRemoveWalk` → inlined into `patchedAssetBody` (with `setWalk`/`removeWalk` helpers)
- `streamReplace` → inlined into `serveModPatched`
- `safeModFile` → inlined into `serveModOverride`
- `loadModsIfChanged` + `loadRules` → collapsed into one function
- `Loaded` struct — no longer used, removed

### Scheduling/crawl collapsed
- `newCDNRequest` → inlined into `handleCDNRelay` and `warmAssetCacheDetail`
- `sleepCtx` → inlined into `warmAssetCacheDetail`
- `forEachIDRange` → inlined into `feedMapIDs` and `parseCrawlSeeds`
- `feedMapIDs` → inlined into `precacheMaps`, then removed
- `parseCrawlSeeds` → inlined into `runMapCrawler`, then removed

## Round 3 — Write-only struct fields & dead regexes

### Removed write-only struct fields (written, never read)
- `dalvikUA` — computed in `NewProxyServer`, never read
- `osVer` — extracted from UA, never read
- `buildId` — extracted from UA, never read

### Removed dead regexes
- `reOsVer` — only used for the removed `osVer` extraction
- `reBuildId` — only used for the removed `buildId` extraction

## Final tally
- **1 god file**: `scripts/cmd/dofus-net-proxy/dofus-net-proxy.go` (4,232 lines)
- **10 files deleted** (5 subpackages + tests + contracts_gen.go)
- **go build ./...**, **go vet ./...**, **go test ./...** — all green
- All trigger-to-sink paths preserved: CONNECT/WebSocket/HTTP relay, `/__cdn/` asset relay, admin control plane, disk cache, mod rules, prefetch/crawl. Only internal structure, dead aliases, unused types, and write-only state were removed.

---

# Second God File — `dofus-network/agent/autopilot.py` (6,148 → 6,074 lines)

## Removed — `_record_observation` no-op method
Defined but only `return None`. Called at 3 sites inside `_wait_out_farm`; all call sites removed with it. Write-only scaffolding with no observable effect.

## Removed — 12 delegate static/class methods (pass-through middlemen)
Each just forwarded to a module-level function of the same name with no transformation:

| Method | Module target | Call sites | Status |
|--------|--------------|------------|--------|
| `_farm_counters` | `_farm_counters` | 3 | removed |
| `_farm_allowed` | `_farm_allowed` | 3 | removed |
| `_world_screen` | `_world_screen` | 2 | removed |
| `_screen_text` | `_screen_text` | 4 | removed |
| `_login_banned` | `_login_banned` | 2 | removed |
| `_login_lockout` | `_login_lockout` | 2 | removed |
| `_quest_data_pending` | `_quest_data_pending` | 2 | removed |
| `_obs_map` | `_obs_map` | 0 (never called) | removed |
| `_obs_cell` | `_obs_cell` | 0 (never called) | removed |
| `_dialog_signature` | `_dialog_signature` | 0 (never called) | removed |
| `_action_complete` | `_action_complete` | 2 | removed |
| `_bridge_alive` | `_bridge_alive` | 2 | removed |

All call sites rewritten to call the module-level function directly.

## Removed — `_log_path` trivial wrapper
Returned `self.log_path`. Called once at `self._log_path().parent.mkdir(...)`; inlined to `self.log_path.parent.mkdir(...)`.

## Removed — write-only state
- `_frame_route` — set at init and in `_check_frame_stall`, never read
- `_waf_blocked` — incremented in `_check_frame_stall`, never read

## Verification
- Python AST parse: OK
- All call sites updated, no dangling `self._xxx` references remain
- 74 lines removed (6,148 → 6,074)