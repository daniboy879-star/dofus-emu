# Formats recon (DOFUS Touch)

Date: 2026-12-01  
Status: Phase 0 recon - complete enough to start a decoder/miner, with noted unknowns.

## 1) Endpoints pulled (as requested)

### `GET https://dt-proxy-production-login.ankama-games.com/manifest.json`

Saved: `recon/manifest.login.json` (177B)

```json
{"files":{"build/styles-native.css":{"filename":"build/styles-native.css","version":"y3eYdJPA"},"build/script.js":{"filename":"build/script.js","version":"X+zA591N"}},"load":[]}
```

Observed: launcher/app manifest only (2 files). Not a full game asset inventory.

### `GET https://dt-proxy-production-login.ankama-games.com/assetMap.json`

Saved: `recon/assetMap.login.json` (22B)

```json
{"files":{},"load":[]}
```

Observed: empty AppLoader asset map on login host. Autoupdate (`client/www/js/autoupdate.js`) configures `assetLoader = new AppLoader('ui', { ..., manifest: 'assetMap.json' })`.

### `GET https://dt-proxy-production-login.ankama-games.com/config.json`

Saved: `recon/config.login.json` (1940B). Key fields:

- `assetsUrl`: `https://dofustouch.cdn.ankama.com/assets/3.3.12_3aBBdvo4IHy0kS1LccWaHBTXI9ekER57`
- `uiUrl`: `https://dofustouch.cdn.ankama.com/assets/ui/1.10.10_Xucqot*S06jnSqGaLxVnr*0S3F06JvCC`
- `dataUrl`: `https://dt-proxy-production-login.ankama-games.com`
- `haapi.id`: 18, `haapi.hostname`: `ankama.com`
- `webAuth`: `authUrl https://auth.ankama.com/`, `deepLink dofustouch://authorized`, `clientId 18`, `referer https://www.dofus-touch.com/`

### `GET https://dt-proxy-production-login.ankama-games.com/assetsVersions.json`

```json
{"assetsVersion":"3.3.12","staticDataVersion":"1.43.23","changedFiles":["/"]}
```

CDN paths under `assetsUrl` returned 403 on direct probe without known file path (S3 AccessDenied), but specific asset paths are fetchable.

## 2) Asset layout (client-observed)

From `client/www/build/script.js`:

- `MAP_PATH="maps/"`, `IMG_PATH="gfx/world/"`, `SKIN_PATH="skins/"`, `BONE_PATH="bones/"`, `ICON_PATH="gfx/icons/"`, `ORNAMENT_PATH="gfx/ornaments/"`, `EMBEDDED_PATH="ui/embedded/"`, `BITMAP_FONTS="ui/bitmapFonts/"`, `WORLDMAP_PATH="gfx/maps/"`, `LOADER_PATH="ui/loader/"`
- `CDV_PATH="cdvfile://localhost/persistent/data/assets"`, `CDV_PATH_ANDROID="file:///__cdvfile_persistent__/data/assets"`
- `ITEM_DIR="gfx/items/"`, `SPELL_DIR="gfx/spells/"`
- Maps loaded as JSON: `r.MAP_PATH+i+".json"` / `r.MAP_PATH+t+".json"` (map/obstacle map).
- Static data loaded via `getDataMap` / `/data/map` endpoint (see §4).

## 3) Map asset format (CDN, confirmed)

Fetched sample:

- URL: `${assetsUrl}/maps/147062786.json`
- Result: `200 application/json`, 9344B
- Top-level keys: `id, topNeighbourId, bottomNeighbourId, leftNeighbourId, rightNeighbourId, shadowBonusOnEntities, cells, midgroundLayer, atlasLayout`
- `cells`: 560 entries (14x40 cell grid for standard map shape). Each cell has at least `l` (integer flags); some have `c`, others may have `f` (elevation seen in bundle code: `this.map.cells[e].f||0`), `s`/`z`/movement/los-related fields depending on cell.
- `midgroundLayer`: object keyed by layer/position; elements reference graphics/sprites.
- `atlasLayout`: atlas/graphics positioning metadata.

### Cell flags (partial, from bundle usage - needs full decode pass)

Bundle checks observed:

- `2!==(2&M.l)` used in LOS checks
- `3===(7&A)` walkable/visible checks
- `1===(this.map.cells[e].l&t)` where `t` depends on fight/roleplay mode
- `32===(32&this.map.cells[e].l)` farm cell
- `64===(64&this.map.cells[e].l)` visible cell
- elevation: `this.map.cells[e].f || 0`

**Decoder requirement:** write a definitive bitfield table by reading the client cell decoder/constants (`isoEngine`/mapRenderer/grid code in `client/beautified/script.js`) before phase 1 mass decode.

## 4) Static data format (login-host /data/map, confirmed)

Endpoint (client `getDataMap`): `POST ${dataUrl}/data/map`  
Request body: `{"class":"<ClassName>","ids":[...optional...]}` (ids omitted for full table fetch, as seen in `getAllDataMap`)  
Response: JSON object keyed by id.

Confirmed samples:

| Class | Request | Result |
|---|---|---|
| `MapPositions` | ids `[147062786]` | `{id,posX,posY,outdoor,capabilities,sounds,subAreaId,worldMap,hasPriorityOnWorldmap}` |
| `Monsters` | ids `[4215]` | `{id,nameId,gfxId,race,grades,look,useSummonSlot,useBombSlot,canPlay,animFunList,canTackle,canBePushed,canBeCarried,canSwitchPos,isBoss,drops,subareas,spells,favoriteSubareaId,...}` |
| `Npcs` | ids `[100]` | `{id,nameId,dialogMessages,dialogReplies,actions,gender,look,animFunList}` |
| `Quests` | ids `[3841]` | `{id,nameId,categoryId,isRepeatable,repeatType,repeatLimit,isDungeonQuest,levelMin,levelMax,isMain,stepIds}` |
| `QuestObjectives` | ids `[13491]` | `{_type,stepId,typeId,mapId,id,dialogId,parameters,coords}` |
| `NpcMessages` | ids `[1]` | `{id,messageId,npcAnimations}` |
| `Months` | full table | 12 entries |

Class names present in bundle `typeNames` (103 classes): AbuseReasons, AchievementCategories, AchievementObjectives, AchievementRewards, Achievements, ActionDescriptions, AlignmentBalance, AlignmentEffect, AlignmentGift, AlignmentOrder, AlignmentRank, AlignmentRankJntGift, AlignmentSides, AlignmentTitles, AlmanaxCalendars, Appearances, Areas, BidHouseCategories, Breeds, CensoredContents, CensoredWords, Challenge, ChatChannels, Companions, Documents, Dungeons, Effects, EmblemBackgrounds, EmblemSymbolCategories, EmblemSymbols, Emoticons, ExternalNotifications, Heads, HintCategory, Hints, Houses, Incarnation, IncarnationLevels, InfoMessages, Interactives, Items, ItemSets, ItemTypes, Jobs, LabyrinthBiome, LabyrinthCubeRecycling, LabyrinthRoom, LivingObjectSkinJntMood, MapCoordinates, MapPositions, MapReferences, MonsterMiniBoss, MonsterRaces, Monsters, MonsterSuperRaces, Months, MountBehaviors, MountBones, Mounts, Notifications, NpcActions, NpcMessages, Npcs, OptionalFeatures, Ornaments, Pack, Pets, PresetIcons, QuestCategory, QuestObjectives, QuestObjectiveTypes, Quests, QuestStepRewards, QuestSteps, RankNames, Recipes, RideFood, Roles, ServerCommunities, ServerGameTypes, ServerPopulations, Servers, ShieldModelsLevels, SkillNames, Skills, SkinMappings, Smileys, SoundBones, SoundUi, SoundUiHook, SpeakingItemsText, SpeakingItemsTriggers, SpellBombs, SpellEffects, SpellLevels, Spells, SpellStates, SpellTypes, StealthBones, SubAreaIdPerCoordinate, SubAreas, SubAreasWorldMapData, SuperAreas, TacticalThemes, TaxCollectorFirstnames, TaxCollectorNames, Tips, TitleCategories, Titles, ToaRank, TypeActions, UniqueDrops, UpgradeTemplates, Url, WorldMaps.

Non-`id` key exceptions in bundle: AbuseReasons._abuseReasonId, AlignmentTitles.sideId, Houses.modelId, InfoMessages.messageId, LivingObjectSkinJntMood.skinId, MapCoordinates.compressedCoords, Recipes.resultId, SpeakingItemsText.textId, SpeakingItemsTriggers.triggersId.

## 5) GFX/UI assets

- GFX paths from bundle: `gfx/items/`, `gfx/spells/`, `gfx/world/`, `gfx/icons/`, `gfx/ornaments/`, `gfx/maps/`, `skins/`, `bones/`, `ui/embedded/`, `ui/bitmapFonts/`, `ui/loader/`.
- Served from versioned `assetsUrl`/`uiUrl` CDN bases; exact file list not enumerated in phase 0 (S3 listing denied). Phase 1 should enumerate by walking known ID spaces from static data (items, spells, monsters, npcs, ornaments, maps, etc.) and recording HTTP status/size/hash.

## 6) Unknowns / blockers for a full decoder

- **Complete cell bitfield**: partially inferred from usage; need authoritative decode from map/grid/cell code.
- **midgroundLayer element schema**: present in map JSON; needs field-by-field decode.
- **atlasLayout schema**: present; needs decode for rendering/element extraction.
- **Full asset inventory by extension/size**: not enumerable from a single manifest; requires walking data tables + CDN probing. This is phase 1 work.
- **Static data table schemas**: sampled, not fully enumerated. Need systematic dump per class and schema extraction.
- **Binary formats (.d2p/.d2o/.d2i/.dlm/.ele)**: not observed in this HTML5 build's strings/paths; map/data appear JSON. Confirm by exhaustive CDN walk in phase 1.
- **i18n/text**: `getText` / dictionary endpoints exist in bundle (`/data/text`, `/data/dictionary` patterns implied); need confirmation and language/version handling.

## 7) Phase 0 stop condition

Formats.md is sufficient to begin a decoder/miner for: (a) static data via `/data/map` POST class+ids, (b) map geometry via `${assetsUrl}/maps/<id>.json`, (c) CDN GFX by ID-derived paths. Cell bitfield and midground element schema must be fully decoded before mass map mining. No phase 1 mining code was written in this recon pass.