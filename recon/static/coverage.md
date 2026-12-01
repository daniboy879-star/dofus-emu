build=ba39ac83aa03
buildVersion=1.74.14
assetsVersion=3.3.12
staticDataVersion=1.43.23

200-with-rows: 119
200-zero-rows: 4
non-200: 0
403-404: 0

zero-row (must be explained):
- text/en|es|fr|pt: /data/text returns 200 0B on lang-only probe (empty_expected=true); endpoint requires id/ids for numeric i18n. UI strings are in dictionary/<lang>.

i18n pass (2026-12-01, tools/build_i18n_text.py):
- Scanned 115 `recon/static/raw/class_*.json` for numeric text-reference IDs: keys matching `*nameId|*descriptionId|*dialogId|*messageId|*titleId|*textId|*captionId|*sayId|*tooltipId|*descId|*shortNameId|*longNameId` (numeric values) and `dialogMessages/dialogReplies` pair second elements.
- Referenced IDs: 50,657 (main sources: class_Npcs.json 48,838 dialogMessages; class_InfoMessages.json 1,440 messageId; class_QuestSteps.json 366 dialogId; class_QuestObjectives.json 13 dialogId). Most nameId/descriptionId in dumps are resolved strings, so no numeric nameId/descriptionId were collected from these dumps.
- Endpoint: `POST https://dt-proxy-production-login.ankama-games.com/data/text` with `{"ids":[...],"lang":"<lang>"}` (batch 200, delay 0.1s). Lang required; response is JSON object `{ "<id>": "<text>", ... }`.
- Fetched/inserted: en=49,917 fr=49,917 es=49,917 pt=49,917 (740 IDs missing in response per lang; likely non-text/object IDs or absent entries). `text.db` table `text(id,value,lang)` now has 49,917 distinct IDs across 4 langs.
