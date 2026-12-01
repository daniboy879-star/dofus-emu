# Recon decisions

- 2026-12-01: Used `dt-proxy-production-login.ankama-games.com` endpoints as specified by mission. `manifest.json` returned 177B with only `build/script.js` and `build/styles-native.css`; `assetMap.json` returned 22B `{"files":{},"load":[]}`. Recorded as observed; did not substitute a guessed endpoint. Cost: asset inventory requires deeper client-bundle/asset-path analysis rather than a single manifest dump.
- 2026-12-01: Remote `build/script.js` fetched (sha256 1b82ed13d74dd7673c357724239fda0878ba50a3759263bf82940a108208460a, 5398030B) differs from local `client/www/build/script.js` (sha256 e2725d96ce82176bb32c1f51490f15d8c56da0bf3c9c006f501a4255d9f4e19f, 5400873B). Both will be documented; local bundle is the one present in workspace.
- 2026-12-01: Phase 0 recon started in parallel with subagents (auth, transport) and direct CDN fetches. No real decode/mining code written before formats.md.
- 2026-12-01: Fetched login-host `config.json` (revealed `assetsUrl`, `uiUrl`, `dataUrl`, `haapi.id=18`, `webAuth.clientId=18`). Saved as `recon/config.login.json`.
- 2026-12-01: Confirmed static data endpoint `POST ${dataUrl}/data/map` with `{"class":..., "ids":[...]}` returns JSON keyed by id; full-table fetch works when `ids` omitted (tested `Months`). Documented 103 typeNames from bundle.
- 2026-12-01: Confirmed map geometry at `${assetsUrl}/maps/<id>.json` (sample 147062786, 560 cells, keys id/neighbours/cells/midgroundLayer/atlasLayout).
- 2026-12-01: Message IDs enumerated from cloned GitHub repos (bubble-bot 899, bolgrot 139) into `recon/message-ids.json`; no numeric wire IDs in source - name is the wire identifier in this Primus/JSON Touch stack. 3 Spectat-flagged message names.
- 2026-12-01: Phase 0 stopped after delivering formats.md, auth.md, transport.md, message-ids.json per mission. No phase 1 mining code written.

## 2026-12-01 - Phase 0/1 re-verification fixes
- Remote `assetsVersions.json` unchanged: `assetsVersion=3.3.12, staticDataVersion=1.43.23, changedFiles=["/"]`. `config.json` unchanged (same assetsUrl/dataUrl/haapi.id=18/serverLanguages en,es,fr,pt).
- Client buildVersion: remote `build/script.js` reports `window.buildVersion="1.74.14"`; local `client/beautified/script.js` reports `1.74.13`. Artifacts must carry `buildVersion` alongside asset/static versions.
- Map 147062786.json re-verified: 200 JSON, 560 cells (14x40). **Cell shape is object `{l,c?}` not int array.** keys={l,c}, l in {64,66,67,71}, c in {-125,1}. In sample: 7/560 cells carry `c` (1.25%), all on l==67.
- `l` bit evidence (literal client checks, `recon/cell_bits.json`): bit0 mov (walkable check), bit1 los/blocker variable, bit2 non-walkable-during-fight/floor-related (5 used in fight mode), bit5 farm (32) unobserved in sample, bit6 visible (64) always set in sample. Named constants MOVEMENT/LINE_OF_SIGHT/FARM not found; evidence is literal.
- `c` settled: border/change-map mask. `getChangeMapFlags` reads `n.c || 0` and returns `{left,right,top,bottom}` via edge-bit tests (`client/beautified/script.js` offset ~7435600, see recon/cell_bits.json). Treat as `override_raw/border_mask`; do not ignore.
- Map assets sparse under versioned root: 147062785/147062787/147194370/147063298 returned S3 AccessDenied while 147062786 is 200. Mass decode must use MapPositions/IDs + `<id>_<key>.json` fallback, log 403 separately from 404.
