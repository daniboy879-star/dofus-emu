#!/usr/bin/env node
'use strict';

// Append-only wire collector for the passive Dofus Touch capture rig.
// Never truncates: kill -9 leaves a complete prefix, restart continues it.

const http = require('http');
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');

const ROOT = path.resolve(__dirname, '..');
const PORT = parseInt(process.env.DOFUS_CAPTURE_PORT || '8766', 10);
const HOST = process.env.DOFUS_CAPTURE_HOST || '127.0.0.1';
const CLIENT_VERSION = process.env.DOFUS_CLIENT_VERSION || 'unknown';

function jsonHeader(extra) {
  return JSON.stringify({ _header: true, client_version: CLIENT_VERSION, captured_at: new Date().toISOString(), ...extra }) + '\n';
}

function wirePath(instance, direction) {
  return path.join(ROOT, 'wire', instance, direction + '.bin');
}
function indexPath(instance) {
  return path.join(ROOT, 'wire', instance, 'index.jsonl');
}
function statePath(instance) {
  return path.join(ROOT, 'capture', 'state', instance + '.json');
}

function ensureHeader(file, extra) {
  let fresh = false;
  try { fresh = fs.statSync(file).size === 0; } catch (e) { fresh = true; }
  if (fresh) fs.appendFileSync(file, jsonHeader(extra));
}

function loadState(instance) {
  try { return JSON.parse(fs.readFileSync(statePath(instance), 'utf8')); }
  catch (e) { return { seq: 0, pageSeq: 0, generation: null, frames: 0 }; }
}
function saveState(instance, state) {
  const p = statePath(instance);
  fs.mkdirSync(path.dirname(p), { recursive: true });
  const tmp = p + '.tmp';
  fs.writeFileSync(tmp, JSON.stringify(state));
  fs.renameSync(tmp, p);
}

function appendFrame(instance, frame, state) {
  const dir = path.join(ROOT, 'wire', instance);
  fs.mkdirSync(dir, { recursive: true });
  const direction = frame.direction === 'server' ? 'server' : 'client';
  ensureHeader(wirePath(instance, direction), { instance, direction });
  ensureHeader(indexPath(instance), { instance, schema: 'wire-index-v1' });

  const kind = frame.kind === 'binary' ? 2 : 1;
  const payload = Buffer.isBuffer(frame.payload) ? frame.payload : Buffer.from(String(frame.payload || ''), 'utf8');
  const digest = crypto.createHash('sha256').update(payload).digest('hex');
  if (frame.sha256 && frame.sha256 !== digest) {
    return { ok: false, error: 'sha256 mismatch' };
  }

  // Idempotence: a re-post after a lost response must not duplicate a frame.
  if (state.lastDigest === digest && state.lastDirection === direction && frame.pageSeq !== undefined && frame.pageSeq === state.lastPageSeq) {
    return { ok: true, seq: state.seq, duplicate: true, sha256: digest };
  }

  const rec = Buffer.allocUnsafe(5 + payload.length);
  rec.writeUInt8(kind, 0);
  rec.writeUInt32BE(payload.length, 1);
  payload.copy(rec, 5);
  const fd = fs.openSync(wirePath(instance, direction), 'a');
  let offset;
  try {
    offset = fs.fstatSync(fd).size;
    fs.writeSync(fd, rec);
    fs.fsyncSync(fd);
  } finally { fs.closeSync(fd); }

  state.seq += 1;
  state.frames += 1;
  if (frame.pageSeq !== undefined) state.pageSeq = frame.pageSeq;
  state.lastDigest = digest;
  state.lastDirection = direction;
  state.lastPageSeq = frame.pageSeq;

  const entry = {
    seq: state.seq,
    page_seq: frame.pageSeq === undefined ? null : frame.pageSeq,
    generation: frame.generation === undefined ? state.generation : frame.generation,
    ts: frame.ts || new Date().toISOString(),
    ts_ms: frame.tsMs === undefined ? null : frame.tsMs,
    direction,
    kind: kind === 2 ? 'binary' : 'text',
    offset,
    length: payload.length,
    sha256: digest,
    socket: frame.socket || null,
    message: frame.message || null
  };
  fs.appendFileSync(indexPath(instance), JSON.stringify(entry) + '\n');
  saveState(instance, state);
  return { ok: true, seq: state.seq, duplicate: false, sha256: digest };
}

const server = http.createServer((req, res) => {
  const u = new URL(req.url, `http://${HOST}:${PORT}`);
  const cors = {
    'Access-Control-Allow-Origin': '*',
    'Access-Control-Allow-Methods': 'GET,POST,OPTIONS',
    'Access-Control-Allow-Headers': 'Content-Type',
  };
  if (req.method === 'OPTIONS') {
    res.writeHead(204, cors);
    res.end();
    return;
  }
  const send = (code, obj) => {
    res.writeHead(code, { 'Content-Type': 'application/json', ...cors });
    res.end(JSON.stringify(obj));
  };
  if (u.pathname === '/__health' && req.method === 'GET') {
    return send(200, { ok: true, port: PORT, client_version: CLIENT_VERSION });
  }
  if (u.pathname === '/__state' && req.method === 'GET') {
    const instance = u.searchParams.get('instance') || 'default';
    return send(200, { ok: true, instance, ...loadState(instance) });
  }
  if (u.pathname === '/frame' && req.method === 'POST') {
    const chunks = [];
    req.on('data', (c) => chunks.push(c));
    req.on('end', () => {
      let body;
      try { body = JSON.parse(Buffer.concat(chunks).toString('utf8')); }
      catch (e) { return send(400, { ok: false, error: 'invalid json: ' + e.message }); }
      const instance = String(body.instance || 'default').replace(/[^A-Za-z0-9_.-]/g, '_');
      const state = loadState(instance);
      try {
        const payload = body.encoding === 'base64' ? Buffer.from(body.payload || '', 'base64') : body.payload;
        const result = appendFrame(instance, { ...body, payload }, state);
        return send(result.ok ? 200 : 409, result);
      } catch (e) {
        return send(500, { ok: false, error: e.message });
      }
    });
    return;
  }
  send(404, { ok: false, error: 'not found' });
});

server.listen(PORT, HOST, () => console.log(`[collector] ${HOST}:${PORT} client_version=${CLIENT_VERSION}`));
