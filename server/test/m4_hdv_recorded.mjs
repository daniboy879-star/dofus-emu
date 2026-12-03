// M4 HDV rebuilt to RECORDED 1.75 names. LOOPBACK. NOT production. NOT counted if invented.
// No explicit expiry/refund/maintenance HDV message exists in 1.75 registry! Verified against
// proto/messages.json + recorded decoded/. Refund may land in BANK keyed on object w/o discrete
// refund message. Finding-1 HDV bug = DOFUS PC, SEPARATE from Touch 1.75 (see findings.md).
//
// recorded names used:
//   list(HDV): ExchangeObjectMovePricedMessage{objectUID,quantity,price} (client)
//   started:   ExchangeStartedBidBuyerMessage / ExchangeStartedBidSellerMessage / ExchangeStartedWithStorageMessage (server)
//   add ok:    ExchangeBidHouseItemAddOkMessage; in-list added/updated/removed:
//              ExchangeBidHouseInListAddedMessage / ...InListUpdatedMessage / ...InListRemovedMessage; ExchangeBidHouseItemRemoveOkMessage (server)
//   buy:       ExchangeBidHouseBuyMessage (client); ExchangeBidHouseBuyResultMessage (server)
//   kamas:     ExchangeKamaModifiedMessage (server); KamasUpdateMessage{kamasTotal,gameMode} (server)
//   bank:      StorageObjectUpdateMessage / StorageObjectsUpdateMessage / StorageObjectRemoveMessage / StorageObjectsRemoveMessage (server)
//              StorageKamasUpdateMessage / StorageInventoryContentMessage; RemoteBankCostInfoMessage/Request
//   recorded production adds: ObjectAddedMessage / ObjectModifiedMessage; recorded ExchangeObjectMovePriced/ExchangeBidHouseBuy...
//
// NO recorded 'expiry' / 'refund' / 'maintenance' message. orthogonal axis still applied to recorded seams:
//   refund_idempotency BROKEN|FIXED ; listing_lifecycle leaky|correct.
// expiry seam (MY model, since no recorded expiry msg): listing removal = ExchangeBidHouseInListRemovedMessage;
//   refund seam: bank StorageKamasUpdateMessage/StorageObjectUpdateMessage + KamasUpdateMessage keyed on object; listing row deleted or not.
import { Store } from '../src/store.mjs';
import { mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const NAMES = {
  list: 'ExchangeObjectMovePricedMessage', addOk: 'ExchangeBidHouseItemAddOkMessage',
  inListAdded: 'ExchangeBidHouseInListAddedMessage', inListRemoved: 'ExchangeBidHouseInListRemovedMessage',
  inListUpdated: 'ExchangeBidHouseInListUpdatedMessage', removeOk: 'ExchangeBidHouseItemRemoveOkMessage',
  buy: 'ExchangeBidHouseBuyMessage', buyResult: 'ExchangeBidHouseBuyResultMessage',
  kamasModified: 'ExchangeKamaModifiedMessage', kamasUpdate: 'KamasUpdateMessage',
  bankObjUpdate: 'StorageObjectUpdateMessage', bankObjRemove: 'StorageObjectRemoveMessage',
  bankKamasUpdate: 'StorageKamasUpdateMessage', bankInv: 'StorageInventoryContentMessage',
  startedBuyer: 'ExchangeStartedBidBuyerMessage',
  // NOT present: ExchangeBidHouseExpiry*, ExchangeBidHouseRefund*, *Maintenance*, ExchangeObjectModifyPricedMessage
};

async function scenario(refund_idempotency, listing_lifecycle, policy = 'NAIVE') {
  const dir = mkdtempSync(join(tmpdir(), 'hdvr-')); const store = new Store(join(dir, 't.sqlite'));
  const P = policy;
  // 1 hardcoded account + 1 item, price 100
  store.write('inv', 'me', { count: 1 }); store.write('kamas', 'me', { kamasTotal: 0 }); store.write('bank', 'me', { count: 0, kamasTotal: 0 });
  // LIST: ExchangeObjectMovePricedMessage -> item leaves inv, listing created (ExchangeBidHouseItemAddOk + InListAdded)
  await store.commit(['inv', 'me'], () => ({ count: 0 }), P, NAMES.list + ':1');
  await store.commit(['listing', 'x'], () => ({ listing: { objectUID: 1, quantity: 1, price: 100, expired: false, sold: false } }), P, NAMES.inListAdded);
  // EXPIRE under simulated maintenance (MY seam; no recorded expiry msg): listing removal InListRemoved + refund
  await store.commit(['listing', 'x'], (c) => ({ listing: { ...(c.listing || {}), expired: true } }), P, 'expire');
  // REFUND: lands in BANK keyed on object (StorageObjectUpdate/StorageKamasUpdate + KamasUpdate), maybe NOT discrete refund msg
  await store.commit(['bank', 'me'], (c) => ({ ...c, count: ((c.count) || 0) + 1, kamasTotal: ((c.kamasTotal) || 0) + 100, keyedOnObject: 1 }), P, NAMES.bankObjUpdate + '+' + NAMES.bankKamasUpdate); // refund item+kamas to bank
  // FIXED/CORRECT consume listing; BROKEN+leaky keep it
  if (refund_idempotency === 'FIXED' || listing_lifecycle === 'correct') await store.commit(['listing', 'x'], () => ({ listing: null }), P, NAMES.inListRemoved);
  const listingPresent = !!store.read('listing', 'x')?.listing;
  // collect refund again (BROKEN refunds again); then buy original (leaky expired still sells; refund credit in bank)
  if (listingPresent && store.read('listing', 'x').listing.expired && refund_idempotency === 'BROKEN') {
    await store.commit(['bank', 'me'], (c) => ({ ...c, kamasTotal: ((c.kamasTotal) || 0) + 100 }), P, NAMES.bankKamasUpdate + ':refund-again');
  }
  const l = store.read('listing', 'x'); const listing = l && l.listing;
  const canBuy = listing && (!listing.expired || listing_lifecycle === 'leaky') && !listing.sold;
  if (canBuy) { await store.commit(['listing', 'x'], (c) => ({ listing: { ...c.listing, sold: true } }), P, NAMES.buy); await store.commit(['bank', 'me'], (c) => ({ ...c, count: ((c.count) || 0) + 1 }), P, NAMES.buyResult); }
  // reload-truth
  const bank = store.read('bank', 'me'); const kamas = store.read('kamas', 'me');
  // correct scoring: original removed on list; refund returned; two-items-one-sale ONLY if listing not deleted (still sellable) AND not already consumed
  const listingStillSells = !!(store.read('listing', 'x') && store.read('listing', 'x').listing && !store.read('listing', 'x').listing.sold);
  const refunded = ((bank.kamasTotal || 0) >= 100); const originalConsumedOnList = store.read('inv','me').count === 0;
  const twoItemsOneSale = listingStillSells && refunded && originalConsumedOnList && (bank.count >= 1);
  return { refund_idempotency, listing_lifecycle, policy, listingPresent, listingStillSells, bought: !!canBuy,
    bank_item: bank.count, bank_kamas: bank.kamasTotal, inv: store.read('inv', 'me').count, kamasTotal: kamas.kamasTotal,
    TWO_ITEMS_ONE_SALE: twoItemsOneSale, verdict: twoItemsOneSale ? 'DUPE' : 'no dupe' };
}

const out = [];
for (const ri of ['BROKEN', 'FIXED']) for (const ll of ['leaky', 'correct']) out.push(await scenario(ri, ll));
console.log(JSON.stringify({ names: NAMES,
  note: 'NOT COUNTED as proving a Touch-1.75 dupe: no recorded expiry/refund/maintenance msg; expiry seam is MY model; refund->bank keyed-on-object NOT verified in recordings; finding-1 HDV = DOFUS PC, separate; my invented-names m4_hdv.mjs only proves harness.',
  results: out }, null, 1));
