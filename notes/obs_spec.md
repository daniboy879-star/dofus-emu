# Phase 1 — Observation Sufficiency (`obs_spec.md`)

## 1. UI Observation Capture Contract

Every capture record MUST include the following UI observation fields at capture time (before tool dispatch):

```json
"ui": {
  "open_panel": "string|null",
  "visible_icon_ids": ["string"],
  "focused_control": "string|null",
  "dialog_open": true,
  "dialog_question_id": 12345,
  "dialog_options": [0, 1]
}
```

This makes the 7 rule-only UI/economy tools (`hdv.buy`, `inv.equip`, `hdv.prices`, `tap.interactive`, `ui.tap`, `ui.icons`, `shop.buy`) observable and learnable.

## 2. Per-Tool Gating Predicates

| Tool | Gating Predicates (`pre`) |
|---|---|
| `farm.start` | `resource_in_range`, `skill_id_valid`, `not_in_fight` |
| `farm.stop` | `is_farming` |
| `fight.join` | `challenge_state`, `target_id_present`, `has_damaging_spell`, `not_in_fight` |
| `fight.pass` | `in_fight`, `is_my_turn` |
| `fight.state` | `in_fight` |
| `fight.plan` | `in_fight`, `is_my_turn` |
| `fight.estimate` | `in_fight_or_challenge` |
| `quest.advance` | `quest_active`, `not_settling`, `npc_or_step_target_present` |
| `quest.list` | `connected` |
| `nav.goto` | `cell_walkable`, `path_exists`, `not_in_fight`, `ap_mp_available` |
| `nav.follow` | `target_actor_present`, `not_in_fight` |
| `ui.tap` | `panel_open`, `icon_id_visible` |
| `ui.icons` | `panel_open` |
| `tap.interactive` | `interactive_id_present`, `in_range` |
| `ui.close_window` | `panel_open` |
| `ui.accept_window` | `panel_open` |
| `ui.press_escape` | `panel_open_or_dialog_open` |
| `inv.equip` | `item_in_bag`, `slot_valid`, `stat_requirement_met` |
| `inv.list` | `connected` |
| `inv.sell` | `item_in_bag`, `npc_shop_open` |
| `hdv.buy` | `hdv_open`, `listing_id_present`, `kamas_ge_price` |
| `hdv.prices` | `hdv_open`, `item_id_present` |
| `hdv.scan` | `hdv_open` |
| `hdv.list` | `hdv_open`, `item_in_bag` |
| `shop.buy` | `shop_open`, `item_id_present`, `kamas_ge_price` |
| `chat.say` | `connected`, `channel_valid` |
| `state.snapshot` | `connected` |
| `safe.stop` | `always_legal` |
| `knowledge.search` | `always_legal` |
| `knowledge.remember` | `always_legal` |
| `knowledge.forget` | `always_legal` |
