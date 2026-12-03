// server/src/stub.mjs — M1a-1 HelloConnect-only stub, Primus server. LOOPBACK ONLY.
//
// Real Primus server (primus@8) handles raw WS framing; we don't reimplement it.
// Accept conn on 127.0.0.1, `spark.write` exactly one HelloConnectMessage with
// dummy salt + 32-byte key, then send NOTHING and hold. No auth/pong. Capture
// inbound `login` raw. No production. Nothing leaves the machine.
//
// STATUS: Primus transport REAL + verifiable with my own Primus test client.
// **Not verified against an UNMODIFIED Dofus Touch 1.75 client.** 1.75 order/
// names from proto/contract.md + client/beautified. wire/real capture only if a
// real client actually sends; empty here. Run: node server/src/stub.mjs
import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import { createRequire } from 'node:module';
const require = createRequire(import.meta.url);
const Primus = require('primus');

const HOST = '127.0.0.1';
const PORT = Number(process.env.STUB_PORT || 8788);
const WIRE_DIR = process.env.WIRE_DIR || 'wire/real';
const SALT = 'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA';
const KEY = Array.from({ length: 32 }, () => 0);

let seq = 0;
function appendReal(direction, payload, meta = {}) {
  try {
    const dir = path.resolve(WIRE_DIR); fs.mkdirSync(dir, { recursive: true });
    const idx = path.join(dir, 'index.jsonl');
    if (!fs.existsSync(idx)) fs.writeFileSync(idx, JSON.stringify({ _header: true, schema: 'wire-index-v1', instance: 'real', client_version: '1.75.0', synthetic: false }) + '\n');
    const bin = path.join(dir, direction === 'server' ? 'server.bin' : 'client.bin');
    const offset = fs.existsSync(bin) ? fs.statSync(bin).size : 0;
    const buf = Buffer.isBuffer(payload) ? payload : Buffer.from(JSON.stringify(payload), 'utf8');
    const len = Buffer.alloc(4); len.writeUInt32BE(buf.length, 0);
    fs.appendFileSync(bin, Buffer.concat([Buffer.from([1]), len, buf]));
    fs.appendFileSync(idx, JSON.stringify({ seq: seq++, direction, kind: 'text', offset, length: buf.length,
      sha256: crypto.createHash('sha256').update(buf).digest('hex'), ts: Date.now() / 1000, socket: null,
      message: meta.message || null, generation: 0, synthetic: false, source: 'server/src/stub.mjs capture' }) + '\n');
  } catch (e) { console.error('appendReal', e.message); }
}

const httpServer = http.createServer();
const primus = new Primus(httpServer, { transformer: 'websockets', parser: 'JSON', pathname: '/primus' });

// serve Primus client lib also at /build/primus.js (client loads <base>/build/primus.js)
const primusClientSource = primus.library();

primus.on('connection', (spark) => {
  console.log(JSON.stringify({ event: 'connect', id: spark.id }));
  spark.write({ _messageType: 'HelloConnectMessage', salt: SALT, key: KEY });   // exactly one
  spark.on('data', (data) => {
    const call = data && data.call;
    console.log(JSON.stringify({ event: 'inbound', call, value: JSON.stringify(data).slice(0, 200) }));
    appendReal('client', Buffer.from(JSON.stringify(data), 'utf8'), { message: call || (data && data._messageType) || null });
  });
  spark.on('end', () => console.log(JSON.stringify({ event: 'end', id: spark.id })));
});

httpServer.on('request', (req, res) => {
  const url = req.url || '';
  if (url === '/build/primus.js' || url === '/primus/primus.js') {
    res.writeHead(200, { 'content-type': 'application/javascript' }); return res.end(primusClientSource);
  }
  res.writeHead(404); res.end();
});

httpServer.listen(PORT, HOST, () => console.log(JSON.stringify({ listening: `${HOST}:${PORT}`, mode: 'Primus HelloConnect-only stub', wire_dir: WIRE_DIR })));
