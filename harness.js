#!/usr/bin/env node
// ============================================================================
// DOFUS Touch protocol harness — WebKitGTK/Photino agent-bridge edition.
//
// This host has NO Chromium and NO CDP (127.0.0.1:9222 is closed). The only
// in-page channel is the app's agent bridge:
//     POST http://127.0.0.1:8893/directive
//     Authorization: Bearer <~/.local/share/DofusFarm/local_secret>
//     -> window.__agentDirective(<payload>)
// Messages are plaintext, above the cipher. Numeric msgids are NOT needed;
// name the message. See coverage.md for what the bridge can and cannot prove.
//
// SCOPE: build/test against a LOCAL emulator or private server. This script
// hard-refuses to arm raw send while the peer looks like Ankama production.
// Dupe-candidate TESTS are separate; this file only provides harness primitives.
//
// Usage:
//   node harness.js selftest
//   node harness.js state
//   node harness.js snapshot
//   node harness.js connection
//   node harness.js rings [--limit N]
//   node harness.js watch [--ms 1000] [--seconds 10]
//   node harness.js allow-send --allow
//   node harness.js send <Name> '<json-payload>' --yes
//   node harness.js verify-reload [--timeout 60]
//
// Requires the page to have loaded the updated scripts/mobile-disguise.js
// (provides debug.raw_send / debug.allow_raw_send / debug.connection_info).
// ============================================================================
'use strict';

const fs = require('fs');
const os = require('os');
const path = require('path');

const BRIDGE = process.env.BRIDGE_URL || 'http://127.0.0.1:8893';
const TARGET = process.env.TARGET_INSTANCE || 'dofus-01';
const ROOT = __dirname;
const DECODED_DIR = path.join(ROOT, 'decoded');

// Production fingerprints we will never arm raw-send against.
const PROD_HOST_RE = /(^|\.)ankama-games\.com$|(^|\.)ankama\.com$|ankama-games|ankama\.com/i;
// Raw send is armed ONLY when the peer is verifiably local/private (emulator),
// not merely "no production fingerprint found in an empty object".
const LOCAL_HOST_RE = /127\.0\.0\.1|localhost|::1|192\.168\.|10\.|172\.(1[6-9]|2\d|3[01])\.|emulator|localhost/i;

function peerSummary(conn) {
  const hay = JSON.stringify(conn || {});
  return {
    has_data: hay.replace(/\s/g, '') !== '{}',
    production: PROD_HOST_RE.test(hay),
    local: LOCAL_HOST_RE.test(hay),
  };
}

function readSecret() {
  const p = path.join(os.homedir(), '.local', 'share', 'DofusFarm', 'local_secret');
  return fs.readFileSync(p, 'utf8').trim();
}

let _seq = 0;
async function directive(tool, args = {}) {
  const secret = readSecret();
  const id = `harness-${Date.now()}-${++_seq}`;
  const body = JSON.stringify({
    id, ts: Date.now(), directive: tool, tool, args,
    source: 'harness.js', target_instance: TARGET,
  });
  const res = await fetch(BRIDGE + '/directive', {
    method: 'POST',
    headers: {
      'host': new URL(BRIDGE).host,
      'authorization': 'Bearer ' + secret,
      'content-type': 'application/json',
    },
    body,
  });
  const text = await res.text();
  let json;
  try { json = JSON.parse(text); } catch { json = { ok: false, raw: text, httpStatus: res.status }; }
  if (!res.ok && !json.error) json.error = `HTTP ${res.status}`;
  return json;
}

// --- reads ---------------------------------------------------------------

async function inspectPath(pathStr, depth = 2) {
  const r = await directive('debug.inspect', { path: pathStr, depth });
  return (r.result && r.result.data && r.result.data.value !== undefined)
    ? r.result.data.value
    : (r.result && r.result.data) || null;
}

async function ring(name, limit) {
  const raw = await inspectPath(name, 1);
  if (!Array.isArray(raw)) return [];
  // ring stores strings 'object' when bounded; re-read elements individually
  const out = [];
  for (let i = 0; i < raw.length; i++) {
    const el = await inspectPath(`${name}.${i}`, 2);
    out.push(el);
  }
  const arr = out.filter((x) => x && typeof x === 'object');
  return typeof limit === 'number' ? arr.slice(-limit) : arr;
}

async function snapshot() {
  const state = await directive('state.snapshot', {});
  const snap = state.snapshot || (state.result && state.result.snapshot) || null;
  const pdKeys = ['kamas', 'inventory', 'objects', 'equipment'];
  const extra = {};
  for (const k of pdKeys) {
    extra[k] = await inspectPath('gui.playerData.inventory.' + k, 2);
  }
  return {
    at: Date.now(),
    state: snap,
    inventory_probe: extra,
    battle_tail: (snap && snap.battle_log_tail) || [],
  };
}

// M0: assert the local emulator's verifiable identity BEFORE arming raw send.
const EMULATOR_HTTP = process.env.EMULATOR_HTTP || 'http://127.0.0.1:8787';
const LOOPBACK_HOSTS = new Set(['127.0.0.1', 'localhost', '::1', '[::1]']);

async function assertIdentity() {
  // refuse non-loopback emulator bases outright
  let baseOk = false;
  try { baseOk = LOOPBACK_HOSTS.has(new URL(EMULATOR_HTTP).hostname); } catch { baseOk = false; }
  if (!baseOk) return { ok: false, reason: 'EMULATOR_HTTP is not loopback', emulator_http: EMULATOR_HTTP };
  let id;
  try {
    const r = await fetch(EMULATOR_HTTP + '/__identity');
    id = await r.json();
  } catch (e) { return { ok: false, reason: 'cannot reach /__identity', error: String(e) }; }
  let expectedSha = null;
  try { expectedSha = JSON.parse(fs.readFileSync(path.join(ROOT, 'msgids.json'), 'utf8')).sha256; } catch {}
  const hay = JSON.stringify(id || {});
  const ok =
    id && id.peer_verified_local === true && id.not_production === true &&
    id.loopback_only === true && !PROD_HOST_RE.test(hay) &&
    (expectedSha ? id.msgids_sha256 === expectedSha : true);
  return { ok, identity: id, expected_msgids_sha256: expectedSha, peer_verified_local: ok };
}

async function connectionInfo() {
  const r = await directive('debug.connection_info', {});
  return (r.result && r.result.data) || (r.result && r.result.ok === false ? {} : r.result) || {};
}

function msgName(m) {
  return String(m.messageType || m._messageType || m.type || m.name || '');
}

async function selftest() {
  const t0 = Date.now();
  // 1. evaluate / read a value and get it back
  const version = await directive('debug.version', {});
  const readOk = !!(version.result && version.result.ok !== false);
  // 2. subscribe to bus events: confirm inbound ring hook is installed + non-empty
  const inRing = await inspectPath('__agentIncomingRing', 1);
  const outRing = await inspectPath('__agentOutgoingRing', 1);
  const inWrapped = !!(await directive('debug.inspect', { path: 'dofus.connectionManager.__agentInWrapped', depth: 1 }))
    .result?.data?.value;
  const outWrapped = !!(await directive('debug.inspect', { path: 'dofus.connectionManager.__agentOutWrapped', depth: 1 }))
    .result?.data?.value;
  const subscribeOk = Array.isArray(inRing) && Array.isArray(outRing) && inWrapped && outWrapped;
  // 3. ping -> pong against the LIVE inbound stream (passive check; no send)
  //    BasicPingMessage/BasicPongMessage flow is already recorded in the rings;
  //    we verify the harness can SEE it, we do not emit a ping here.
  const incoming = await ring('__agentIncomingRing');
  const outgoing = await ring('__agentOutgoingRing');
  const pingSeen = incoming.some((m) => msgName(m).endsWith('BasicPingMessage') || msgName(m) === 'BasicPingMessage');
  const pongSeen = incoming.some((m) => msgName(m).endsWith('BasicPongMessage') || msgName(m) === 'BasicPongMessage');
  const conn = await connectionInfo();
  const peer = peerSummary(conn);
  return {
    read_evaluate_ok: readOk,
    read_sample: version.result && version.result.data,
    subscribe_bus_ok: subscribeOk,
    incoming_hook: inWrapped, outgoing_hook: outWrapped,
    incoming_count: incoming.length, outgoing_count: outgoing.length,
    ping_seen: pingSeen, pong_seen: pongSeen,
    raw_send_armed: peer.local && !peer.production && peer.has_data,
    peer_looks_like_production: peer.production ? true : (peer.has_data ? false : null),
    peer_verified_local: peer.local && !peer.production,
    connection_info: conn,
    ms: Date.now() - t0,
    verdict: (readOk && subscribeOk) ? 'BRIDGE-OK' : 'BRIDGE-FAIL',
  };
}

async function armSend(allow) {
  // Hard guard: arm raw send ONLY if the peer is verifiably a local/private
  // emulator. Refuse if production OR unverifiable. Never arm on unknown.
  const conn = await connectionInfo();
  const idn = await assertIdentity();
  if (allow) {
    const p = peerSummary(conn);
    if (p.production || PROD_HOST_RE.test(JSON.stringify(idn))) {
      return { ok: false, reason: 'peer looks like Ankama production; refusing to arm raw send', connection_info: conn, peer: p, identity: idn };
    }
    // prefer verifiable emulator identity (M0); else require in-page local peer
    const emulatorVerified = idn.ok === true;
    if (!emulatorVerified && !p.has_data) {
      return { ok: false, reason: 'no verifiable local emulator identity AND connection_info unavailable; refusing', connection_info: conn, peer: p, identity: idn };
    }
    if (!emulatorVerified && !p.local) {
      return { ok: false, reason: 'peer is not verifiably local/private; refusing to arm raw send', connection_info: conn, peer: p, identity: idn };
    }
  }
  const r = await directive('debug.allow_raw_send', { allow });
  if (r.ok === false || (r.result && r.result.ok === false)) {
    return { ok: false, reason: 'in-page handler refused (is updated mobile-disguise.js loaded?)', bridge: r, connection_info: conn };
  }
  return { ok: true, bridge: r, connection_info: conn };
}

async function sendRaw(name, payload, userConfirmed) {
  if (!userConfirmed) {
    throw new Error('refusing: raw send needs --yes AND a local emulator target');
  }
  const arm = await armSend(true);
  if (!arm.ok) throw new Error('refusing: ' + arm.reason);
  if (!process.env.HARNESS_ALLOW_RAW_SEND) {
    throw new Error('refusing: set env HARNESS_ALLOW_RAW_SEND=1 to enable raw send');
  }
  // write-ahead journal (harness addition): record every send with pre/post
  // kamasTotal + item snapshot. Finding: on production, errored items are
  // deleted with NO rollback; a dupe you can't attribute is a dupe you can't defend.
  const walPath = path.join(DECODED_DIR, 'wal.jsonl');
  const pre = await walSnapshot();
  const entry = { t: Date.now(), name, payload, policy: null, pre, post: null };
  fs.appendFileSync(walPath, JSON.stringify({ ...entry, phase: 'pre' }) + '\n');   // write-AHEAD
  const r = await directive('debug.raw_send', { name, payload, confirm: name });
  const post = await walSnapshot();
  fs.appendFileSync(walPath, JSON.stringify({ ...entry, phase: 'post', result: r, post }) + '\n');
  return r;
}

// cheapest dupe signal: kamasTotal is ABSOLUTE; a jump with no matching send is
// out-of-band. gameMode filtered out. (Not production; emulator truth.)
async function walSnapshot() {
  try {
    const kamas = await inspectPath('gui.playerData.inventory.kamas', 1);
    const inv = await inspectPath('gui.playerData.inventory.objects', 1);
    return { kamasTotal: (kamas && kamas.kamasTotal) ?? kamas ?? null, items: Array.isArray(inv) ? inv.length : null, gameMode: null };
  } catch { return { kamasTotal: null, items: null, gameMode: null }; }
}

// Brisage rate is a PASSIVE, zero-risk, GLOBAL-per-item oracle (not attributable
// to you): a collapsing brisage rate on a 150+ item is corroboration that
// someone is duplicating + window open. Record it; never infer attribution.
// (DOFUS-PC community signal Feb-2026; not proven for Touch 1.75.)

async function verifyReload(timeoutS = 60) {
  const before = await snapshot();
  const t0 = Date.now();
  await directive('debug.reload', {});
  // wait for bridge to come back and report in_world again
  let after = null;
  let connected = false;
  while ((Date.now() - t0) / 1000 < timeoutS) {
    await new Promise((r) => setTimeout(r, 1000));
    try {
      const s = await snapshot();
      if (s.state && s.state.connected && s.state.in_world) { after = s; connected = true; break; }
    } catch { /* reloading */ }
  }
  return {
    reloaded: connected,
    seconds_waited: Math.round((Date.now() - t0) / 1000),
    before, after,
    // only `after` (post-reload) may be treated as truth:
    post_reload_truth: after,
  };
}

// --- CLI -----------------------------------------------------------------

function arg(flag, dflt = null) {
  const i = process.argv.indexOf(flag);
  return i >= 0 ? process.argv[i + 1] : dflt;
}
function has(flag) { return process.argv.includes(flag); }

(async () => {
  const cmd = process.argv[2] || 'selftest';
  const out = {};
  switch (cmd) {
    case 'selftest': out.result = await selftest(); break;
    case 'state': out.result = (await directive('state.snapshot', {})).snapshot || null; break;
    case 'snapshot': out.result = await snapshot(); break;
    case 'connection': out.result = await connectionInfo(); break;
    case 'rings': {
      const limit = parseInt(arg('--limit', '20'), 10);
      out.outgoing = await ring('__agentOutgoingRing', limit);
      out.incoming = await ring('__agentIncomingRing', limit);
      out.battle = await ring('__agentBattleRing', limit);
      break;
    }
    case 'watch': {
      const ms = parseInt(arg('--ms', '1000'), 10);
      const seconds = parseInt(arg('--seconds', '10'), 10);
      let lastOut = 0, lastIn = 0;
      const tEnd = Date.now() + seconds * 1000;
      while (Date.now() < tEnd) {
        const o = await ring('__agentOutgoingRing');
        const i = await ring('__agentIncomingRing');
        for (; lastOut < o.length; lastOut++) console.log(JSON.stringify({ dir: 'out', ...o[lastOut] }));
        for (; lastIn < i.length; lastIn++) console.log(JSON.stringify({ dir: 'in', ...i[lastIn] }));
        await new Promise((r) => setTimeout(r, ms));
      }
      return;
    }
    case 'allow-send': out.result = await armSend(has('--allow')); break;
    case 'assert-identity': out.result = await assertIdentity(); break;
    case 'send': {
      const name = process.argv[3];
      const payload = process.argv[4] ? JSON.parse(process.argv[4]) : {};
      if (!name) throw new Error('send <Name> <json-payload> [--yes]');
      out.result = await sendRaw(name, payload, has('--yes'));
      break;
    }
    case 'verify-reload':
      out.result = await verifyReload(parseInt(arg('--timeout', '60'), 10));
      break;
    default:
      console.error('unknown command:', cmd);
      process.exit(2);
  }
  console.log(JSON.stringify(out, null, 1));
})().catch((e) => { console.error(JSON.stringify({ ok: false, error: String(e && e.message || e) })); process.exit(1); });
