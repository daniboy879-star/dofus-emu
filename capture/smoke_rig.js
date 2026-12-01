#!/usr/bin/env node
'use strict';

// End-to-end smoke test for the passive capture rig, without the game.
//
// Serves a page that opens a WebSocket with a ticket in the URL, exchanges one
// message each way and closes itself; runs collector.js and driver.js against it
// exactly as capture/run.py does; then checks wire/<instance>/index.jsonl for a
// client frame, a server frame and a close record.
//
// This is the only test that proves the injected hook actually runs in a real
// Chromium page. Everything else tests the exporter against a synthetic wire.
//
// Run: node capture/smoke_rig.js   (prints a JSON summary; exit 1 on failure)

const { spawn } = require('child_process');
const crypto = require('crypto');
const fs = require('fs');
const http = require('http');
const net = require('net');
const os = require('os');
const path = require('path');

const ROOT = path.resolve(__dirname, '..');
const INSTANCE = 'smoke_' + process.pid + '_' + Date.now();
const TICKET = 'SMOKE_TICKET_abcdef0123456789';
const failures = [];

function freePort() {
  return new Promise((resolve, reject) => {
    const s = net.createServer();
    s.on('error', reject);
    s.listen(0, '127.0.0.1', () => {
      const port = s.address().port;
      s.close(() => resolve(port));
    });
  });
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function wsFrame(text) {
  const payload = Buffer.from(text, 'utf8');
  if (payload.length >= 126) throw new Error('smoke frame too large for this encoder');
  return Buffer.concat([Buffer.from([0x81, payload.length]), payload]);
}

async function main() {
  const chrome = process.env.DOFUS_CHROME || '/usr/bin/chromium';
  if (!fs.existsSync(chrome)) {
    console.log(JSON.stringify({ skip: 'no chromium at ' + chrome }));
    return 0;
  }

  const [httpPort, collectorPort, cdpPort] = await Promise.all([freePort(), freePort(), freePort()]);
  const page = `<!doctype html><meta charset="utf-8"><script>
    window.__rig = { messages: [], closed: false };
    var ws = new WebSocket('ws://127.0.0.1:${httpPort}/primus?ticket=${TICKET}&language=fr');
    ws.onopen = function () {
      ws.send(JSON.stringify({ call: 'sendMessage', data: { type: 'QuestAdvanceRequest', data: {} } }));
    };
    ws.onmessage = function (e) { window.__rig.messages.push(e.data); };
    ws.onclose = function () { window.__rig.closed = true; console.log('smoke: close event'); };
    setTimeout(function () { console.log('smoke: calling close'); try { ws.close(); } catch (e) { console.log('smoke: close threw ' + e); } }, 900);
  </script>`;

  const httpServer = http.createServer((req, res) => {
    res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' });
    res.end(page);
  });
  httpServer.on('upgrade', (req, socket) => {
    const key = req.headers['sec-websocket-key'];
    const accept = crypto.createHash('sha1')
      .update(key + '258EAFA5-E914-47DA-95CA-C5AB0DC85B11').digest('base64');
    socket.write('HTTP/1.1 101 Switching Protocols\r\n'
      + 'Upgrade: websocket\r\nConnection: Upgrade\r\n'
      + 'Sec-WebSocket-Accept: ' + accept + '\r\n\r\n');
    socket.on('error', () => {});
    socket.write(wsFrame(JSON.stringify({ _messageType: 'MapComplementaryInformationsDataMessage', mapId: 1 })));
    // A browser only fires `close` once the peer answers the close handshake, so
    // the smoke server has to play the server's part: echo the client's close.
    socket.on('data', (buf) => {
      if (buf.length && (buf[0] & 0x0f) === 0x8) {
        socket.write(Buffer.from([0x88, 0x00]));
        socket.end();
      }
    });
  });
  await new Promise((r) => httpServer.listen(httpPort, '127.0.0.1', r));

  const profile = path.join(os.tmpdir(), 'opencode', 'smoke-profile-' + INSTANCE);
  fs.mkdirSync(profile, { recursive: true });
  const env = {
    ...process.env,
    DOFUS_INSTANCE: INSTANCE,
    DOFUS_CLIENT_VERSION: 'smoke',
    DOFUS_CAPTURE_PORT: String(collectorPort),
    DOFUS_CAPTURE_URL: `http://127.0.0.1:${collectorPort}`,
    DOFUS_CDP_PORT: String(cdpPort),
    DOFUS_PAGE_URL: `http://127.0.0.1:${httpPort}/page.html`,
    DOFUS_PROFILE: profile,
    DOFUS_DURATION_MS: '6000',
    DOFUS_CHROME: chrome,
    DOFUS_GENERATION: 'smoke-g1',
    DOFUS_PAGE_FROM: '0',
  };

  const collector = spawn('node', [path.join(__dirname, 'collector.js')], { cwd: ROOT, env, stdio: 'pipe' });
  collector.stdout.on('data', () => {});
  collector.stderr.on('data', (d) => failures.push('collector: ' + String(d).trim()));

  // Wait for the collector to answer before starting the browser.
  let ready = false;
  for (let i = 0; i < 50 && !ready; i++) {
    try {
      const r = await fetch(`http://127.0.0.1:${collectorPort}/__health`);
      ready = r.ok;
    } catch (e) { await sleep(100); }
  }
  if (!ready) failures.push('collector never became healthy');

  const driverLog = path.join(os.tmpdir(), 'opencode', `smoke-driver-${INSTANCE}.log`);
  const driver = spawn('node', [path.join(__dirname, 'driver.js')], {
    cwd: ROOT, env, stdio: ['ignore', 'pipe', 'pipe'],
  });
  let driverOut = '';
  driver.stdout.on('data', (d) => { driverOut += String(d); });
  driver.stderr.on('data', (d) => { driverOut += String(d); });
  await new Promise((resolve) => driver.on('exit', resolve));
  fs.writeFileSync(driverLog, driverOut);
  try { collector.kill('SIGTERM'); } catch (e) {}
  httpServer.close();

  const index = path.join(ROOT, 'wire', INSTANCE, 'index.jsonl');
  let entries = [];
  try {
    entries = fs.readFileSync(index, 'utf8').split('\n').filter(Boolean).map((l) => JSON.parse(l))
      .filter((r) => !r._header);
  } catch (e) {
    failures.push('no wire index at ' + index);
  }

  const client = entries.filter((e) => e.direction === 'client');
  const server = entries.filter((e) => e.direction === 'server');
  const close = entries.filter((e) => (e.message || {}).type === 'socket_close');

  if (!/hook verified/.test(driverOut)) failures.push('driver never reported a verified hook');
  if (client.length < 1) failures.push('no client frame captured');
  if (server.length < 1) failures.push('no server frame captured');
  if (close.length < 1) failures.push('no socket_close record');
  else if (close[close.length - 1].message.client_close !== true) {
    failures.push('socket_close did not record a client-initiated close');
  }
  if (!entries.every((e) => String(e.socket || '').includes(TICKET))) {
    failures.push('frame records lost the socket URL (connection grouping would collapse)');
  }

  // The ticket must survive in wire/ (the exporter redacts on the way out) and
  // must not appear in the driver log.
  if (fs.existsSync(driverLog) && fs.readFileSync(driverLog, 'utf8').includes(TICKET)) {
    failures.push('driver log leaked the ticket');
  }

  const summary = {
    instance: INSTANCE,
    frames: entries.length,
    client: client.length,
    server: server.length,
    closes: close.length,
    hookVerified: /hook verified/.test(driverOut),
    driverLog,
    wire: path.join(ROOT, 'wire', INSTANCE),
    failures,
  };

  // Clean up the smoke instance so it never looks like a real capture.
  if (!process.env.SMOKE_KEEP) {
    try { fs.rmSync(path.join(ROOT, 'wire', INSTANCE), { recursive: true, force: true }); } catch (e) {}
    try { fs.rmSync(profile, { recursive: true, force: true }); } catch (e) {}
  }

  console.log(JSON.stringify(summary, null, 2));
  return failures.length ? 1 : 0;
}

main()
  .then((code) => process.exit(code))
  .catch((e) => { console.log(JSON.stringify({ failures: [String(e && e.stack || e)] })); process.exit(1); });
