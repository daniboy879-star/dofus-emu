// capture/collector.js — receives read-only raw-frame events, appends to wire/. UNVERIFIED.
//
// Referenced by tools/export_wire.py ("capture/inject.template.js -> collector.js
// -> wire/<instance>/") but ABSENT. Two modes:
//   in-page (recommended on WebKitGTK, no extra port): inject.template.js posts
//     via window.__rawCollectorPost; a same-page bridge forwards to this collector
//     over the EXISTING 8893 agent bridge, OR you export window.__dumpRawFrames()
//     and feed it to tools/export_wire.py.
//   loopback HTTP (emulator only): POST /raw on a 127.0.0.1 collector port.
//
// Emits append-only wire/<instance>/{server,client}.bin + index.jsonl in the
// proto/wire_read.py format: kind(1=text|2=binary)+u32BE len+payload, with
// per-frame sha256. kind=1 text / kind=2 binary (UNVERIFIED against real bytes).
//
// NO TRAFFIC ADDED. Read-only. Emulator/private only. See proto/framing.md.
'use strict';
const http = require('http');
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');

const ROOT = path.resolve(__dirname, '..');
const WIRE = path.join(ROOT, 'wire');
const HOST = '127.0.0.1';
const PORT = Number(process.env.COLLECTOR_PORT || 8899);
const INSTANCE = process.env.WIRE_INSTANCE || 'local';

function record(payload, kind) {
  const len = Buffer.alloc(4); len.writeUInt32BE(payload.length, 0);
  return Buffer.concat([Buffer.from([kind]), len, payload]);
}

function appendFrame(f) {
  const dir = f.dir === 'out' ? 'client' : 'server';
  const direction = dir; // wire_read uses 'client'/'server'
  const payload = Buffer.from(f.bytes_b64 || '', 'base64');
  const isBinary = f.is_binary === true;            // unknown by default -> text
  const kind = isBinary ? 2 : 1;
  const instDir = path.join(WIRE, INSTANCE);
  fs.mkdirSync(instDir, { recursive: true });
  const binFile = path.join(instDir, (direction === 'server' ? 'server' : 'client') + '.bin');
  const offset = fs.existsSync(binFile) ? fs.statSync(binFile).size : 0;
  fs.appendFileSync(binFile, record(payload, kind));
  const indexFile = path.join(instDir, 'index.jsonl');
  if (!fs.existsSync(indexFile)) {
    fs.writeFileSync(indexFile, JSON.stringify({ _header: true, schema: 'wire-index-v1', instance: INSTANCE, client_version: '1.75.0', synthetic: false }) + '\n');
  }
  fs.appendFileSync(indexFile, JSON.stringify({
    seq: 0, direction, kind: isBinary ? 'binary' : 'text', offset, length: payload.length,
    sha256: crypto.createHash('sha256').update(payload).digest('hex'),
    ts: (f.t || Date.now()) / 1000, socket: null, message: null, generation: 0, synthetic: false, source: 'capture/collector.js raw capture',
  }) + '\n');
}

const server = http.createServer((req, res) => {
  if (req.method === 'POST' && req.url === '/raw') {
    const chunks = [];
    req.on('data', (c) => chunks.push(c));
    req.on('end', () => {
      try { appendFrame(JSON.parse(Buffer.concat(chunks).toString('utf8'))); res.writeHead(204); }
      catch { res.writeHead(400); }
      res.end();
    });
  } else { res.writeHead(404); res.end(); }
});
server.listen(PORT, HOST, () => console.log(`raw collector http://${HOST}:${PORT} -> wire/${INSTANCE}`));
