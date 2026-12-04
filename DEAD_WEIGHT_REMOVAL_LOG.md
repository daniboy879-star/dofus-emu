# Dead-Weight Removal Log — dofus-net-proxy (scripts/cmd/dofus-net-proxy + scripts/netproxy)

## Files deleted (entirely)
- `scripts/cmd/dofus-net-proxy/contracts_gen.go` — Generated schema documents `BridgeDirectiveDocument`, `BridgeHealthDocument`, `ToolCallDocument` and all their Parse/Validate/Encode functions. Grep over `scripts/` shows zero callers; they are dead generated code with no trigger-to-sink path.
- `scripts/netproxy/cache/cache.go` — Collapsed into `dofus-net-proxy.go`. Its types (`Budget`, `BufferPool`, `NegativeCache`) and helpers (`CopyBounded`, `AssetPath`, `MirrorRelPath`, `MirrorPathFor`, `ReadFileLimited`, `DetectMimeType`) are used only by this proxy.
- `scripts/netproxy/dns/dns.go` — `Resolver` has one implementation, used only via the `NewFastDNSResolver` alias. Inlined into the main file.
- `scripts/netproxy/patcher/patcher.go` — `Rule`/`PatchOp`/`Loaded`/`Load`/`ApplyJSONPatch`/`StreamReplace`/`jsonPointer*` are consumed only by this proxy's mod rules. Inlined.
- `scripts/netproxy/prefetch/pool.go` — `Pool`/`Job` has one consumer (`scheduleMapPrefetch`). Inlined.
- `scripts/netproxy/tunnel/tunnel.go` — `GameTunnel`, `ActivityWriter`, `Prelude`, `ReadClientPrelude`, `ProveRoute`, `DialSocks5`, `SocksAuth`, `ConnectThrough`, `HTTPConnect`, `TuneTCPConn`, `HalfCloseOrClose` are single-implementation connection primitives. Inlined.

## Type aliases deleted (1-to-1 re-exports, zero logic)
- `bufferedConn`, `connDialer` (`nptunnel`) — unused aliases.
- `DNSCacheEntry`, `FastDNSResolver` + `NewFastDNSResolver` (`npdns`) — alias + alias-var; resolver constructed directly now.
- `modPatchOp`, `modRule` (`nppatch`) — alias of structs; fields referenced directly.
- `tunnelPrelude` (`nptunnel.Prelude`), `gameTunnel` (`nptunnel.GameTunnel`), `activityWriter` (`nptunnel.ActivityWriter`) — alias of struct types; struct names used directly.

## Pass-through wrappers deleted (forward arguments, no transformation)
- `socksAuth` → `nptunnel.SocksAuth`; `dialUpstreamSocks5` → `nptunnel.DialSocks5`; `readConnectResponse` → `nptunnel.ReadConnectResponse`; `httpConnect` → `nptunnel.HTTPConnect`; `connectThrough` → `nptunnel.ConnectThrough`; `tuneTCPConn` → `nptunnel.TuneTCPConn`; `halfCloseOrClose` → `nptunnel.HalfCloseOrClose`; `atomicReplaceFile` → `npcache.AtomicReplaceFile`; `detectMimeType` → `npcache.DetectMimeType`; `assetCachePath` → `npcache.AssetPath`; `mirrorRelPath` → `npcache.MirrorRelPath`; `mirrorPathFor` → `npcache.MirrorPathFor`; `readFileLimited` → `npcache.ReadFileLimited`; `readClientPrelude` → `nptunnel.ReadClientPrelude`; `proveRoute` → `nptunnel.ProveRoute`.
- Each collapsed into its caller; no behavioral change.

## Write-only state deleted
- `upstreamHealthy` (`atomic.Bool`) — written in `watchUpstream`, `doDial`, `dialChainRoute`, `main`; **never read** anywhere. Removed with all its `.Store` calls. `watchUpstream` now just logs reachability change via a local prior-state bool.
- `cdnUpstream` field on `ProxyServer` — assigned in `main` (line 3441) but never read. Removed.

## Dead configuration deleted
- `hopIndexEvery` const + `-hop-index-every` flag — declared and parsed, but the periodic ticker hardcodes `10 * time.Second`; the value never influences control flow. Removed const, flag, and assignment.

## Telemetry simplified (kept route, dropped generated schema)
- `/__telemetry` and `/__profiler` still served, but `EncodeProxyTelemetryDocument`/`ProxyTelemetryDocument` (from deleted `contracts_gen.go`) replaced with inline `json.Marshal` of a plain map. The `ProxyTelemetry` struct (rttHistory, connsTotal/Failed/Bytes, snapshot) is retained only because these two admin routes read it; it is now a small inline struct instead of a separate type.

## What survived (Real Trigger → Real Sink preserved)
- WebView2 data plane: CONNECT tunnels, WebSocket upgrades, HTTP/HTTPS relay, `/__cdn/` asset relay, CORS, hotlink headers, gzip handling, disguise-script injection into HTML.
- Egress: SOCKS5/HTTP upstreams, hop racing, pinned exit per game session, `dofus.local` virtual-host rewrite, first-byte proof, exit cooldown/recovery, direct-dial fallback guarded by `-allow-direct`.
- Disk cache: serve-from-cache, budget-shedded store, negative cache (403/404), TTL expiry, mirror hardlinks, cache-header policy (no-store for JSON/zero-byte, immutable for versioned binaries).
- Mods: `rules.json` block/override/patch/replace with path traversal protection.
- Prefetch/crawl: neighbour map JSON + tile warming, rate-limited pool, BFS crawler — triggered by map loads (Real Trigger), writes to disk cache (Real Sink).
- Admin control plane: `/__files`, `/__warm`, `/__delete`, `/__health`, `/__telemetry`, `/__profiler`, `/__audit` behind bearer token + loopback + Origin checks.
- CLI flags, INI/env config resolution, loopback bind enforcement, graceful shutdown.

## Public inputs / Real Sinks unchanged
Same listening port, same routes, same upstream destinations, same cache dir layout, same CLI flags, same responses to the game client and to admin callers. Only internal file boundaries, wrapper functions, unused aliases, and write-only state were removed.