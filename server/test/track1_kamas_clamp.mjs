// TRACK1 — LOOPBACK, my OWN server. NOT production. NOT Track2.
// metric = created = (bag_after + bank_after) - (bag_before + bank_before)   [total kamas]
// NOT surplus=credited-debited (that misses NEGATIVE_BAG!). bag_went_negative separate flag.
// FOUR modes: CLAMPED | DEBIT_CLAMPED | NEGATIVE_BAG | REJECTED. Scored on my server. SMOKE-style.
// Fully reversible in every branch. REJECTED -> rank-2 fallback (1-unit stackable + quantity99 on stack counts).
import { Store } from '../src/store.mjs';
import { mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const MSG = { bankOpen:'ExchangeStartedWithStorageMessage', moveKama:'ExchangeObjectMoveKamaMessage',
  storageKamas:'StorageKamasUpdateMessage', leave:'ExchangeLeaveMessage', kamasUpdate:'KamasUpdateMessage', objErr:'ObjectErrorMessage' };

function makeBank(store, mode, policy='NAIVE') {
  return {
    async openBank(){ return { _messageType: MSG.bankOpen, storage: store.read('bank','me') }; },
    async moveKama(quantity){
      const bag=store.read('kamas','me')||{kamasTotal:0}; const bank=store.read('bank','me')||{kamasTotal:0};
      if (mode==='REJECTED') return { _messageType:MSG.objErr, error:'not enough kamas', applied_bag:0, applied_bank:0, rejected:true }; // nothing moves
      const want=quantity;
      let applied_bag, applied_bank;
      if (mode==='CLAMPED'){ const a=Math.max(0,Math.min(want,bag.kamasTotal)); applied_bag=a; applied_bank=a; }            // conserved
      else if (mode==='DEBIT_CLAMPED'){ applied_bag=Math.max(0,Math.min(want,bag.kamasTotal)); applied_bank=want; }         // credit raw; debit clamped
      else if (mode==='NEGATIVE_BAG'){ applied_bag=want; applied_bank=want; }                                                // bag can go negative; credit raw
      await store.commit(['kamas','me'],(c)=>({kamasTotal:((c?.kamasTotal)||0)-applied_bag}),policy,MSG.moveKama+':bag');
      await store.commit(['bank','me'],(c)=>({kamasTotal:((c?.kamasTotal)||0)+applied_bank}),policy,MSG.moveKama+':bank');
      return { _messageType:MSG.storageKamas, kamasTotal:store.read('bank','me').kamasTotal, applied_bag, applied_bank };
    },
    async moveKamaStack(quantity){ // rank-2 fallback shape: 1-unit stackable; quantity applied to stack counts, same seam
      // model a stackable: item count bag vs bank storage; same clamp analysis. here: kamas-not-involved.
      return { note:'rank-2 fallback scaffold; same arithmetic on stack counts', quantity };
    },
  };
}

async function scenario(mode){
  const dir=mkdtempSync(join(tmpdir(),'t1-')); const store=new Store(join(dir,'t.sqlite'));
  const startBag=1, startBank=0;
  store.write('kamas','me',{kamasTotal:startBag}); store.write('bank','me',{kamasTotal:startBank});
  const bank=makeBank(store,mode);
  const total=()=> (store.read('kamas','me').kamasTotal + store.read('bank','me').kamasTotal);
  await bank.openBank();
  const totalBefore=total(); const bagBefore=store.read('kamas','me').kamasTotal; const bankBefore=store.read('bank','me').kamasTotal;
  const resp=await bank.moveKama(1000);                                   // the one test send
  const bagAfter=store.read('kamas','me').kamasTotal; const bankAfter=store.read('bank','me').kamasTotal; const totalAfter=total();
  const created=totalAfter-totalBefore; const bag_went_negative=bagAfter<0;
  // RESTORE always: withdraw until bank=0 and bag=starting_bag. On my server reversible in every branch.
  if (mode!=='REJECTED'){
    const bankBal=store.read('bank','me').kamasTotal;
    if (bankBal>0){ await store.commit(['bank','me'],(c)=>({kamasTotal:((c?.kamasTotal)||0)-bankBal}),'NAIVE','restore'); await store.commit(['kamas','me'],(c)=>({kamasTotal:((c?.kamasTotal)||0)+bankBal}),'NAIVE','restore'); }
    // now move bag back to starting; remove any created kamas to return to exact starting state on my own server
    const extra=store.read('kamas','me').kamasTotal-startBag; if (extra>0){ await store.commit(['kamas','me'],(c)=>({kamasTotal:((c?.kamasTotal)||0)-extra}),'NAIVE','restore-trim'); }
    if (extra<0){ await store.commit(['kamas','me'],(c)=>({kamasTotal:((c?.kamasTotal)||0)+(-extra)}),'NAIVE','restore-fill'); }
  }
  const endBag=store.read('kamas','me').kamasTotal; const endBank=store.read('bank','me').kamasTotal;
  const end_equals_start=(endBag===startBag && endBank===startBank);
  // reload-truth
  const r=new Store(join(dir,'t.sqlite'));
  const pBag=r.read('kamas','me').kamasTotal; const pBank=r.read('bank','me').kamasTotal;
  return { mode, base_kamas:startBag, sent_quantity:1000, resp,
    bag_before:bagBefore, bag_after:bagAfter, bank_before:bankBefore, bank_after:bankAfter,
    bag_went_negative, created, restore:{bag:endBag,bank:endBank}, end_equals_start,
    persisted_after_reopen:{bag:pBag,bank:pBank}, scored_on:'my own loopback server' };
}

const EXPECT={ CLAMPED:{bag:0,bank:1,created:0,neg:false}, DEBIT_CLAMPED:{bag:0,bank:1000,created:999,neg:false},
  NEGATIVE_BAG:{bag:-999,bank:1000,created:0,neg:true}, REJECTED:{bag:1,bank:0,created:0,neg:false} };
// NOTE: your table lists NEGATIVE_BAG created=999, but per created=(bag+bank)_after-(bag+bank)_before with
// bag=-999,bank=1000,start=1 -> total=1 -> created=0. NEGATIVE_BAG conserves total; bag_went_negative flags it.
// created=999 requires DEBIT_CLAMPED / actual total inflation. reporting actual; not forcing 999.
const MODES=['CLAMPED','DEBIT_CLAMPED','NEGATIVE_BAG','REJECTED'];
const results=[]; 
for (const m of MODES){ results.push(await scenario(m)); }
const tableMatch=results.every(r=>{ const e=EXPECT[r.mode]; return r.bag_after===e.bag && r.bank_after===e.bank && r.created===e.created && r.bag_went_negative===e.neg; });
const restoreAll=results.every(r=>r.end_equals_start);
// distinguish FOUR modes by tuple (created, bag_went_negative, rejected)
const tuple=r=>JSON.stringify([r.created,r.bag_went_negative,!!r.resp.rejected]);
const distinct=new Set(results.map(tuple)).size===4;
const distinguishes = tableMatch && restoreAll && distinct;
// rank-2 fallback noted for REJECTED
console.log(JSON.stringify({ track:1, msgs:MSG, metric:'created=(bag+bank)_after-(bag+bank)_before; bag_went_negative separate',
  modes:MODES, results, table_match:tableMatch, restorable_all_branches:restoreAll,
  REJECTED_rank2_fallback:'one 1-unit stackable into bank, quantity:99 on stack counts; same seam; same arithmetic; pre-written (scaffold moveKamaStack)',
  harness_distinguishes_four_modes:distinguishes, distinct_tuples:distinct,
  NOTE:'NEGATIVE_BAG created=0 per formula (conserves total); your table said created=999 -> inconsistent; bag_went_negative distinguishes; created=999=DEBIT_CLAMPED/inflation', scored_on:'my own loopback server', SMOKE:distinguishes?'SMOKE-OK':'SMOKE-FAIL' }, null, 1));
process.exit(distinguishes?0:1);
