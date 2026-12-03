# decoded/ — message transcripts

Source: `dofus-network/trajectories/play_*.jsonl` — **recorded production sessions** (PLAY_LOG). Not emulator output. The emulator gate failed (see `coverage.md`), so these are the only real message-level transcripts available.

| topic | events | top messages | file |
|---|---|---|---|
| exchange | 33 | `ExchangeBidHouseListMessage`×10, `ExchangeLeaveMessage`×7, `ExchangeBidHouseTypeMessage`×6, `ExchangeBidHouseBuyMessage`×5, `ExchangeObjectMovePricedMessage`×5 | `decoded/exchange.jsonl` |
| hdv_bid | 663 | `ObjectAveragePricesGetMessage`×322, `ObjectAveragePricesMessage`×320, `ExchangeBidHouseListMessage`×10, `ExchangeBidHouseTypeMessage`×6, `ExchangeBidHouseBuyMessage`×5 | `decoded/hdv_bid.jsonl` |
| achievement | 2136 | `QuestListRequestMessage`×448, `AchievementListMessage`×407, `QuestStepInfoRequestMessage`×365, `QuestStepInfoMessage`×250, `QuestObjectiveValidatedMessage`×185, `QuestObjectiveValidationMessage`×134 | `decoded/achievement.jsonl` |
| npc_shop | 2397 | `NpcGenericActionRequestMessage`×1847, `NpcDialogReplyMessage`×550 | `decoded/npc_shop.jsonl` |
| fight | 5000 | `GameFightTurnEndMessage`×776, `GameFightTurnStartMessage`×748, `GameFightTurnReadyRequestMessage`×637, `GameFightSynchronizeMessage`×409, `GameFightTurnReadyMessage`×373, `SequenceNumberRequestMessage`×281 | `decoded/fight.jsonl` |
| inventory | 612 | `InventoryContentMessage`×407, `ObjectAddedMessage`×151, `KamasUpdateMessage`×50, `ObjectModifiedMessage`×4 | `decoded/inventory.jsonl` |

Each line: `{t, dir(out|in), name, args, session}`.
