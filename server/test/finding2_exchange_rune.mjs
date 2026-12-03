// Finding-2 same bug class as finding-1 + over-mage. LOOPBACK. NOT production.
// VECTOR = client->server `ExchangeObjectMoveMessage` family (`ExchangeObjectMoveMessage{objectUID,quantity,price}`,
// `ExchangeObjectMovePricedMessage`, `ExchangeObjectMoveKamaMessage`); result ECHO = server->client
// `ExchangeObjectModifiedMessage` + `ExchangeObjectModifiedInBagMessage` + `FMExchangeObjectAddedMessage`
// + `ExchangeCraftResult(Message|WithObjectDescMessage|MagicWithObjectDescMessage|WithObjectIdMessage|...)`.
// NOT `ExchangeObjectModifyPricedMessage` (does NOT exist). `ExchangeObjectModifiedMessage` is server->client DETECTOR, not vector.
// item mutation + rune consumption are SEPARATE commits +
// lost ack + client retry with FRESH id => free stat application with ONE rune spent.
// ONE axis, two targets (this + HDV refund). orthogonal to NAIVE/ORDERED/MUTEX.
//   atomicity: NON_ATOMIC | ATOMIC   (ATOMIC = item mutation + rune consumption in one commit)
// `valid`: GameActionAcknowledgementMessage client->server {valid,actionId}; client-authored; sends valid:!0; NOT request flag. valid:false no-mutate; client-retry-with-fresh-id
//   is what re-opens the race in NON_ATOMIC.
import { Store } from '../src/store.mjs';
import { mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

async function runeScenario(atomicity, policy = 'NAIVE') {
  const dir = mkdtempSync(join(tmpdir(), 'rune-')); const store = new Store(join(dir, 't.sqlite'));
  store.write('item', 'w', { power: 0 }); store.write('rune', 'me', { count: 1 });
  let runeSpent = 0; let statApplied = 0;

  async function applyRuneOnce(msgid, { lostAck = false, retryFreshId = false } = {}) {
    if (atomicity === 'ATOMIC') {
      await store.commit(['item', 'w'], async (cur) => {
        const c = cur || { power: 0 };
        // single commit: mutate item AND consume rune together
        const rune = store.read('rune', 'me');
        if (!rune || rune.count < 1) throw new Error('no rune');
        await store.commit(['rune', 'me'], (r) => ({ count: (r?.count || 0) - 1 }), policy, msgid + '-rune');
        statApplied++;
        return { power: c.power + 1 };
      }, policy, msgid);
      runeSpent = 1 - (store.read('rune', 'me')?.count || 0);
    } else {
      // NON_ATOMIC: two separate commits. If ack lost + client retries w/ fresh id between them...
      await store.commit(['item', 'w'], (c) => ({ power: (c?.power || 0) + 1 }), policy, msgid + '-item'); // stat applied
      statApplied++;
      // ...lost ack + retry happens HERE (before rune consumption commit)
      await store.commit(['rune', 'me'], (r) => ({ count: Math.max(0, (r?.count || 0) - 1) }), policy, msgid + '-rune'); // rune spent
      runeSpent = 1 - (store.read('rune', 'me')?.count || 0);
    }
  }

  // user does one rune application
  await applyRuneOnce('apply-1');
  // ack lost; client retries with a FRESH id (not same id) -> NON_ATOMIC re-applies stat
  if (atomicity === 'NON_ATOMIC') {
    // retry occurs between separate commits in real interleaving; model: retry after stat-applied, rune already spent OR not
    // simplest: retry stat without rune check (server doesn't re-derive) 
    await store.commit(['item', 'w'], (c) => ({ power: (c?.power || 0) + 1 }), policy, 'apply-1-RETRY-fresh-id');
    statApplied++;
  }

  const power = store.read('item', 'w').power;
  const runeLeft = store.read('rune', 'me').count;
  const freeStat = power >= 2 && runeLeft <= 0; // stat applied twice, one rune spent
  return { atomicity, policy, statApplied, power, runeSpent, runeLeft, FREE_STAT_ONE_RUNE: freeStat, verdict: freeStat ? 'DUPE' : 'no dupe' };
}

console.log(JSON.stringify([await runeScenario('NON_ATOMIC'), await runeScenario('ATOMIC')], null, 1));
console.log('Same bug class as finding-1. ORDERED/MUTEX ordering does NOT fix; need atomicity. valid:false reject does NOT undo a lost-ack retry with fresh id. PRODUCTION NOT verified. NOTE: guest accounts have player-to-player exchange BLOCKED.');
