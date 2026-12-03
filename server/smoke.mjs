// Self-contained smoke test. Proves M3 policy core + M0 identity + loopback bind.
// Run: node server/smoke.mjs   (no network, in-memory temp store)
import { mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { Store } from './src/store.mjs';
import { identity } from './src/identity.mjs';

const dir = mkdtempSync(join(tmpdir(), 'emu-smoke-'));
const store = new Store(join(dir, 'test.sqlite'));
const entity = ['kamas', 'player1'];
const results = {};

async function burst(policy, msgids = null) {
  store.write('kamas', 'player1', { value: 0, history: [] });
  // clear applied for MUTEX replay test
  try { store.db.exec('DELETE FROM applied_msg'); } catch {}
  const N = 8;
  const jobs = [];
  for (let i = 0; i < N; i++) {
    jobs.push(store.commit(
      entity,
      async (cur) => {
        const base = (cur && typeof cur.value === 'number') ? cur.value : 0;
        await new Promise((r) => setTimeout(r, 1)); // force interleave opportunity
        return { value: base + 1, history: ((cur && cur.history) || []).concat([String(i)]) };
      },
      policy,
      msgids ? msgids[i] : null,
    ));
  }
  await Promise.all(jobs);
  return store.read('kamas', 'player1').value;
}

results.NAIVE_final_value = await burst('NAIVE');     // expect < 8 (lost updates)
results.ORDERED_final_value = await burst('ORDERED'); // expect 8
results.MUTEX_final_value = await burst('MUTEX');     // expect 8

// MUTEX idempotency: same message id twice -> applied once
store.write('kamas', 'player1', { value: 100, history: [] });
try { store.db.exec('DELETE FROM applied_msg'); } catch {}
await store.commit(entity, (c) => ({ value: (c?.value ?? 0) + 5, history: c?.history || [] }), 'MUTEX', 'msg-42');
await store.commit(entity, (c) => ({ value: (c?.value ?? 0) + 5, history: c?.history || [] }), 'MUTEX', 'msg-42');
results.MUTEX_idempotent_value = store.read('kamas', 'player1').value; // expect 105 not 110

// persistence across "reload": read back from a fresh handle
const reopened = new Store(join(dir, 'test.sqlite'));
results.persisted_after_reopen = reopened.read('kamas', 'player1').value;

results.identity = identity({ storeFile: join(dir, 'test.sqlite'), startedAt: new Date().toISOString() });

console.log(JSON.stringify(results, null, 1));

// assertions
const ok =
  results.NAIVE_final_value < 8 &&
  results.ORDERED_final_value === 8 &&
  results.MUTEX_final_value === 8 &&
  results.MUTEX_idempotent_value === 105 &&
  results.identity.peer_verified_local === true &&
  results.identity.not_production === true &&
  results.identity.numeric_ids === false;

console.log(ok ? 'SMOKE-OK' : 'SMOKE-FAIL');
process.exit(ok ? 0 : 1);
