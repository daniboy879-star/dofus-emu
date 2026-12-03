// five-run (+ runs 6/7) sequence matrix on my OWN server. NOT production.
// `lastEndMsgActionId`. GameActionAcknowledgementMessage{valid,actionId} client->server; client authors actionId+valid.
// Q: strict watermark vs high-water? AND is watermark advanced by SERVER accounting or trusted CLIENT ack?
//
// watermark_on='apply'  : lastEnd advances when action applied
// watermark_on='ack'    : lastEnd advances ONLY on GameActionAcknowledgementMessage
class SequenceTracker {
  constructor(mode, watermark_on = 'apply') { this.mode = mode; this.watermark_on = watermark_on; this.lastEnd = -Infinity; }
  apply(id, valid = true) {
    if (!valid) return { applied: false, reason: 'valid=false', lastEnd: this.lastEnd };
    const reject = this.mode === 'strict' ? id <= this.lastEnd : id < this.lastEnd;
    if (reject) return { applied: false, reason: 'rejected', lastEnd: this.lastEnd };
    if (this.watermark_on === 'apply') this.lastEnd = Math.max(this.lastEnd, id);
    return { applied: true, lastEnd: this.lastEnd };
  }
  ack(actionId, valid = true) { // client-authored ack
    if (this.watermark_on === 'ack' && valid) this.lastEnd = Math.max(this.lastEnd, actionId); // trusted watermark
    return { lastEnd: this.lastEnd, watermark_on: this.watermark_on };
  }
}

function run1to5(mode, watermark_on) {
  const RUNS = [
    { run: 1, send: [1, 1], label: 'id 1, then 1' },
    { run: 3, send: [2, 1], label: 'id 2, then 1' },
    { run: 4, send: [1, 5], label: 'id 1, then 5' },
    { run: 5, send: [5, 1], label: 'id 5, then 1' },
  ];
  const rows = [];
  for (const r of RUNS) {
    const t = new SequenceTracker(mode, watermark_on); const results = r.send.map((id) => t.apply(id)); rows.push({ run: r.run, label: r.label, results });
  }
  // run2 concurrent on snapshot
  const snap = new SequenceTracker(mode, watermark_on).lastEnd;
  const concA = new SequenceTracker(mode, watermark_on); concA.lastEnd = snap;
  const concB = new SequenceTracker(mode, watermark_on); concB.lastEnd = snap;
  const a2 = concA.apply(1); const b2 = concB.apply(2);
  rows.splice(1, 0, { run: 2, label: 'id 1, id 2 concurrent', results: { snapshot: [a2, b2], after: Math.max(a2.lastEnd, b2.lastEnd) } });
  return rows;
}

// run 6: apply id 1, send NO ack, re-send id 1. dupes if watermark only moves on ack.
function run6(mode, watermark_on) {
  const t = new SequenceTracker(mode, watermark_on);
  const first = t.apply(1);          // applied, NOT yet acked
  // no ack...
  const second = t.apply(1);         // re-send id 1
  return { applied1: first.applied, resend1_applied: second.applied, lastEnd: t.lastEnd, watermark_on,
    DUPE_NO_UNIQUE_ID: first.applied && second.applied };
}
// run 7: apply id 1, ack id 5 (ahead of reality), then send id 3. does 3 apply? does 6?
function run7(mode, watermark_on) {
  const t = new SequenceTracker(mode, watermark_on);
  t.apply(1); t.ack(5, true);        // client-authored ack id 5 ahead
  const id3 = t.apply(3);            // then id 3
  const id6 = new SequenceTracker(mode, watermark_on); id6.lastEnd = t.lastEnd; const id6r = id6.apply(6); // would 6 apply after?
  return { lastEnd_after_ack5: t.lastEnd, id3_applied: id3.applied, id3_lastEnd: id3.lastEnd, id6_applied_after: id6r.applied, id6_lastEnd: id6r.lastEnd, watermark_on };
}

console.log('=== runs 1-5 (strict) ===');
for (const w of ['apply', 'ack']) { console.log(`-- watermark_on=${w}`); for (const r of run1to5('strict', w)) console.log(` run${r.run} ${r.label.padEnd(28)} ${JSON.stringify(r.results).slice(0,100)}`); }
console.log('\n=== run 6: apply id1, NO ack, re-send id1 ===');
for (const w of ['apply', 'ack']) console.log(` strict watermark_on=${w}`, JSON.stringify(run6('strict', w)));
console.log('\n=== run 7: apply id1, ack id5 (ahead), then id3; then id6 ===');
for (const w of ['apply', 'ack']) console.log(` strict watermark_on=${w}`, JSON.stringify(run7('strict', w)));
console.log('\n`GameActionAcknowledgementMessage` client->server {valid,actionId}; client authors BOTH; sends valid:!0; no valid:false.');
console.log('If watermark trusts client ack (watermark_on=ack / client-owned lastEndMsgActionId): strictness == client honesty; run6 dupes w/o unique id; run7 = "ack poisoning".');
console.log('PRODUCTION `lastEndMsgActionId` rule NOT verified.');
