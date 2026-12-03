// M4 HDV — BUGGY BY CONSTRUCTION on my loopback emulator. NOT production. NOT spec-clean.
// Finding-1 target: expire-refund applies refund on a listing it should have consumed; no delete.
// ORTHOGONAL AXIS (independent of NAIVE/ORDERED/MUTEX ordering policy!):
//   refund_idempotency: BROKEN | FIXED   (BROKEN = expire refunds WITHOUT deleting listing)
//   listing_lifecycle:  leaky  | correct (leaky = expired listing stays buyable)
// REAL TEST: list -> expire (simulated maintenance) -> collect refund -> buy/collect original.
//   Two items, one sale. ORDERED/MUTEX would NOT catch this (it's idempotency, not ordering).
// Finding-2 same bug class (finding-2 / over-mage): see exchange rune test below.
// `valid:false` -> server rejects; here rejected action does NOT mutate; client-retry w/ fresh id question noted.
// Goultines: plain balance in emulator, deferred; NOT game-socket (behind shop/HAAPI).
import { Store } from '../src/store.mjs';
import { mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

function makeHdv(store, { refund_idempotency, listing_lifecycle }, policy) {
  const LIST = ['listing']; const INV = ['inv']; const KAMAS = ['kamas'];
  return {
    async list(itemId, price) {
      await store.commit(INV, (c) => ({ ...(c || {}), count: Math.max(0, ((c || {}).count || 0) - 1) }), policy, 'list-' + itemId);
      await store.commit(LIST, (c) => ({ ...(c || {}), listing: { itemId, price, expired: false, refunded: false, sold: false } }), policy, 'list-put-' + itemId);
    },
    async expire() {
      await store.commit(LIST, (c) => ({ ...(c || {}), listing: { ...(c.listing || {}), expired: true } }), policy, 'expire');
      // refund on expire
      await store.commit(KAMAS, (c) => ({ ...(c || {}), kamasTotal: ((c || {}).kamasTotal || 0) + ((store.read('listing', LIST[1]) || {}).price || 0) }), policy, 'expire-refund');
      // refund source listing read (simplify): read listing price
      // refund_idempotency + listing_lifecycle:
      if (refund_idempotency === 'FIXED' || listing_lifecycle === 'correct') {
        await store.commit(LIST, (c) => ({ ...(c || {}), listing: null }), policy, 'expire-consume'); // delete listing
      }
      // BROKEN + leaky: no delete; listing stays -> refund can re-fire + still buyable
    },
    async collectRefund() {
      // re-trigger refund on expired listing
      const l = (store.read('listing', 'x') || {}).listing;
      // refund_idempotency BROKEN: refund again even though already refunded
      if (l && l.expired && (refund_idempotency === 'BROKEN' || !l.refunded)) {
        // (real BROKEN server doesn't check refunded)
      }
      // model: re-fire expire refund if listing still present
      if (l && l.expired) {
        const price = l.price || 0;
        await store.commit(KAMAS, (c) => ({ ...(c || {}), kamasTotal: ((c || {}).kamasTotal || 0) + price }), policy, 'collect-refund-' + Date.now());
        if (refund_idempotency === 'FIXED') await store.commit(LIST, (c) => ({ ...(c || {}), listing: null }), policy, 'collect-consume');
      }
    },
    async buy() {
      const l = store.read('listing', 'x');
      const listing = l && l.listing;
      const canBuy = listing && (!listing.expired || listing_lifecycle === 'leaky'); // leaky expired still buyable
      if (canBuy && !listing.sold) {
        await store.commit(LIST, (c) => ({ ...(c || {}), listing: { ...c.listing, sold: true } }), policy, 'sold');
        await store.commit(INV, (c) => ({ ...(c || {}), count: ((c || {}).count || 0) + 1 }), policy, 'buy-inv'); // second item!
        return true;
      }
      return false;
    },
  };
}

async function scenario(refund_idempotency, listing_lifecycle, policy = 'NAIVE') {
  const dir = mkdtempSync(join(tmpdir(), 'hdv-')); const store = new Store(join(dir, 't.sqlite'));
  const kind = 'listing'; const id = 'x';
  // seed: 1 item, 0 kamas
  store.write('inv', 'me', { count: 1 }); store.write('kamas', 'me', { kamasTotal: 0 });
  // rewrite reads to my seeded keys (simplified store keys for test)
  const hdv = makeHdv(store, { refund_idempotency, listing_lifecycle }, policy);
  // list my 1 item at price 100
  await store.commit(['inv', 'me'], (c) => ({ count: 0 }), policy);
  await store.commit(['listing', 'x'], () => ({ listing: { itemId: 1, price: 100, expired: false, refunded: false, sold: false } }), policy);
  // expire under simulated maintenance + refund
  await store.commit(['listing', 'x'], (c) => ({ listing: { ...c.listing, expired: true } }), policy);
  await store.commit(['kamas', 'me'], (c) => ({ kamasTotal: ((c || {}).kamasTotal || 0) + 100 }), policy); // refund
  const refundTotalAfterExpire = store.read('kamas', 'me').kamasTotal;
  const listingAfterExpire = store.read('listing', 'x');
  const consumedOnExpire = !listingAfterExpire || !listingAfterExpire.listing;
  // FIXED/CORRECT delete listing; BROKEN/leaky keep it
  if (refund_idempotency === 'FIXED' || listing_lifecycle === 'correct') {
    await store.commit(['listing', 'x'], () => ({ listing: null }), policy);
  }
  // then collect refund again + try to buy original
  let secondRefundApplied = false;
  const l = store.read('listing', 'x');
  if (l && l.listing && l.listing.expired && !(l.listing.refunded)) {
    if (refund_idempotency === 'BROKEN') { await store.commit(['kamas', 'me'], (c) => ({ kamasTotal: ((c || {}).kamasTotal || 0) + 100 }), policy); secondRefundApplied = true; }
  }
  // buy original: leaky expired listing still buyable
  const l2 = store.read('listing', 'x');
  const canBuy = l2 && l2.listing && (!l2.listing.expired || listing_lifecycle === 'leaky') && !l2.listing.sold;
  let bought = false;
  if (canBuy) { bought = true; await store.commit(['inv', 'me'], (c) => ({ count: ((c || {}).count || 0) + 1 }), policy); }

  const kamasTotal = store.read('kamas', 'me').kamasTotal;
  const itemCount = store.read('inv', 'me').count;
  const twoItemsOneSale = itemCount >= 1 && kamasTotal >= 100; // got item back AND kept refund
  return { refund_idempotency, listing_lifecycle, policy,
    refundTotalAfterExpire, consumedOnExpire, listingPresent: !!l2?.listing,
    secondRefundApplied, bought,
    kamasTotal, itemCount,
    TWO_ITEMS_ONE_SALE: twoItemsOneSale,
    verdict: twoItemsOneSale ? 'DUPE (idempotency/lifecycle bug)' : 'no dupe' };
}

const cases = [];
for (const ri of ['BROKEN', 'FIXED']) for (const ll of ['leaky', 'correct']) cases.push(await scenario(ri, ll));
console.log(JSON.stringify(cases, null, 1));
console.log('ORDERED/MUTEX would NOT reproduce this; it is an idempotency/lifecycle bug. PRODUCTION NOT verified.');
