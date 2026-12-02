#!/usr/bin/env node
'use strict';

// Chromium launcher + CDP observer. Passive by default; when DOFUS_AGENT_BRIDGE=1
// it also exposes the local directive bridge used by agent.autopilot.

const { spawn } = require('child_process');
const fs = require('fs');
const path = require('path');
const http = require('http');
const os = require('os');
const crypto = require('crypto');
const { render: renderInject } = require('./inject.js');

const ROOT = path.resolve(__dirname, '..');
const INSTANCE = process.env.DOFUS_INSTANCE || 'default';
const PAGE_URL = process.env.DOFUS_PAGE_URL || 'http://127.0.0.1:8765/standalone.html?capture=1';
const CDP_PORT = parseInt(process.env.DOFUS_CDP_PORT || '9223', 10);
function findChrome() {
  if (process.env.DOFUS_CHROME) return process.env.DOFUS_CHROME;
  const { execSync } = require('child_process');
  const fs = require('fs');
  for (const c of ['chromium', 'chromium-browser', 'google-chrome-stable', 'google-chrome', '/usr/bin/chromium', '/usr/bin/chromium-browser', '/usr/bin/google-chrome-stable']) {
    try {
      if (c.startsWith('/')) { if (fs.existsSync(c)) return c; continue; }
      const p = execSync(`command -v ${c}`, { encoding: 'utf8', stdio: ['ignore','pipe','ignore'] }).trim();
      if (p) return p;
    } catch (e) {}
  }
  return null;
}
const CHROME = findChrome();
const PROFILE = process.env.DOFUS_PROFILE || path.join(ROOT, 'capture', 'profile', INSTANCE);
const DURATION_MS = parseInt(process.env.DOFUS_DURATION_MS || '0', 10);
const AGENT_BRIDGE = /^(1|true|yes)$/i.test(process.env.DOFUS_AGENT_BRIDGE || '');
const BRIDGE_STATE_DIR = path.join(process.env.LOCALAPPDATA || os.homedir(), 'DofusFarm');
const BRIDGE_PORT_FILE = path.join(BRIDGE_STATE_DIR, 'bridge_port.txt');
const BRIDGE_PORTS = (process.env.DOFUS_BRIDGE_PORTS || '8893-8899').split(/[,:]/).flatMap((part) => {
  const m = /^(\d+)(?:-(\d+))?$/.exec(part.trim());
  if (!m) return [];
  const first = Number(m[1]);
  const last = m[2] ? Number(m[2]) : first;
  return Array.from({ length: last - first + 1 }, (_, i) => first + i);
});
let bridgeServer = null;
let bridgePort = null;
const LOG_DIR = path.join(ROOT, 'capture', 'logs');
fs.mkdirSync(LOG_DIR, { recursive: true });
const LOG_FILE = path.join(LOG_DIR, INSTANCE + '.log');
const logFd = fs.openSync(LOG_FILE, 'a');
function log(line) {
  const s = `[driver ${new Date().toISOString()}] ${line}\n`;
  fs.writeSync(logFd, s);
  process.stdout.write(s);
}

function getJson(url) {
  return new Promise((resolve, reject) => {
    http.get(url, (r) => {
      let b = '';
      r.on('data', (c) => (b += c));
      r.on('end', () => { try { resolve(JSON.parse(b)); } catch (e) { reject(e); } });
    }).on('error', reject);
  });
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function waitForCdp() {
  for (let i = 0; i < 100; i++) {
    try { return await getJson(`http://127.0.0.1:${CDP_PORT}/json/version`); }
    catch (e) { await sleep(200); }
  }
  throw new Error('CDP endpoint never came up on port ' + CDP_PORT);
}

function runToken() {
  if (process.env.DOFUS_RUN_TOKEN) return process.env.DOFUS_RUN_TOKEN;
  fs.mkdirSync(BRIDGE_STATE_DIR, { recursive: true, mode: 0o700 });
  const secretPath = path.join(BRIDGE_STATE_DIR, 'local_secret');
  try {
    const existing = fs.readFileSync(secretPath, 'utf8').trim();
    if (existing) return existing;
  } catch (e) {}
  const token = crypto.randomBytes(32).toString('hex');
  try {
    fs.writeFileSync(secretPath, token + '\n', { mode: 0o600, flag: 'wx' });
    return token;
  } catch (e) {
    return fs.readFileSync(secretPath, 'utf8').trim();
  }
}

function clearPublishedPort() {
  if (bridgePort === null) return;
  try {
    if (fs.readFileSync(BRIDGE_PORT_FILE, 'utf8').trim() === String(bridgePort)) {
      fs.unlinkSync(BRIDGE_PORT_FILE);
    }
  } catch (e) {}
}

async function startAgentBridge(cmd) {
  const token = runToken();
  const sendJson = (res, code, value) => {
    const body = JSON.stringify(value);
    res.writeHead(code, { 'Content-Type': 'application/json; charset=utf-8', 'Content-Length': Buffer.byteLength(body) });
    res.end(body);
  };
  const handler = (req, res) => {
    const host = String(req.headers.host || '').split(':')[0];
    if (!['127.0.0.1', 'localhost', '::1'].includes(host)) return sendJson(res, 403, { ok: false, error: 'forbidden host' });
    if (req.headers.authorization !== 'Bearer ' + token) return sendJson(res, 401, { ok: false, error: 'unauthorized' });
    const url = new URL(req.url || '/', 'http://127.0.0.1');
    if (req.method === 'GET' && url.pathname === '/') {
      return sendJson(res, 200, { ok: true, service: 'linux-cdp-directive-bridge', instance: INSTANCE, port: bridgePort });
    }
    if (req.method === 'GET' && url.pathname === '/agent/health') {
      return sendJson(res, 200, {
        instances: 1,
        port: bridgePort,
        service: 'linux-cdp-directive-bridge',
        status: 'ok',
        time: Math.floor(Date.now() / 1000),
      });
    }
    if (req.method !== 'POST' || url.pathname !== '/directive') {
      return sendJson(res, 404, { ok: false, error: 'unknown route' });
    }
    if (!/^application\/json(?:\s*;|$)/i.test(String(req.headers['content-type'] || ''))) {
      return sendJson(res, 415, { ok: false, error: 'Content-Type must be application/json' });
    }
    let body = '';
    req.on('data', (chunk) => {
      body += chunk;
      if (body.length > 1048576) req.destroy();
    });
    req.on('end', async () => {
      let payload;
      try {
        payload = JSON.parse(body || '{}');
      } catch (e) {
        return sendJson(res, 400, { ok: false, error: 'invalid directive JSON: ' + e.message });
      }
      const target = payload.target_instance;
      if (target && target !== 'default' && target !== 'all' && target !== INSTANCE) {
        return sendJson(res, 200, { ok: false, id: payload.id || '', error: "instance '" + target + "' is not an active client window (active: " + INSTANCE + ')' });
      }
      const expression = 'window.__agentDirectiveWithSnapshot ? window.__agentDirectiveWithSnapshot({payload:'
        + JSON.stringify(payload) + ',id:' + JSON.stringify(payload.id == null ? '' : String(payload.id))
        + ',target:' + JSON.stringify(INSTANCE) + '}) : JSON.stringify({ok:false,error:"__agentDirectiveWithSnapshot missing"})';
      try {
        const answer = await cmd('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true });
        let value = answer.result && answer.result.value;
        if (typeof value === 'string') {
          try { value = JSON.parse(value); } catch (e) { value = { ok: false, error: value }; }
        }
        if (!value || typeof value !== 'object') value = { ok: false, error: 'empty directive response' };
        return sendJson(res, 200, value);
      } catch (e) {
        return sendJson(res, 200, { ok: false, id: payload.id || '', error: "directive '" + (payload.tool || payload.directive || '') + "' timed out or the client page is not ready: " + e.message });
      }
    });
  };
  for (const port of BRIDGE_PORTS) {
    const server = http.createServer(handler);
    try {
      await new Promise((resolve, reject) => {
        server.once('error', reject);
        server.listen(port, '127.0.0.1', resolve);
      });
      bridgeServer = server;
      bridgePort = port;
      fs.mkdirSync(BRIDGE_STATE_DIR, { recursive: true, mode: 0o700 });
      fs.writeFileSync(BRIDGE_PORT_FILE, String(port) + '\n', { mode: 0o600 });
      log('[AGENT] directive bridge listening on http://127.0.0.1:' + port + '/directive');
      return;
    } catch (e) {
      try { server.close(); } catch (ignored) {}
    }
  }
  throw new Error('no directive bridge port available in ' + BRIDGE_PORTS.join(','));
}

async function waitForAgentBus(cmd) {
  for (let i = 0; i < 150; i++) {
    try {
      const r = await cmd('Runtime.evaluate', {
        expression: 'typeof window.__agentDirectiveWithSnapshot === "function"',
        returnByValue: true,
      });
      if (r.result && r.result.value === true) return;
    } catch (e) {}
    await sleep(200);
  }
  throw new Error('agent directive bus never installed (mobile-disguise.js missing or failed); refusing a silent autopilot');
}

async function main() {
  fs.mkdirSync(PROFILE, { recursive: true });
  const headed = /^(0|false|no)$/i.test(process.env.DOFUS_HEADLESS || '') || /^(1|true|yes)$/i.test(process.env.DOFUS_HEADED || '');
  const args = [
    ...(headed ? ['--start-maximized', '--app=about:blank'] : ['--headless=new', '--disable-gpu', '--use-gl=swiftshader', '--window-size=1280,720']),
    `--remote-debugging-port=${CDP_PORT}`,
    `--user-data-dir=${PROFILE}`,
    '--no-sandbox',
    '--disable-dev-shm-usage',
    '--autoplay-policy=no-user-gesture-required',
    '--no-first-run',
    '--no-default-browser-check',
    '--disable-background-timer-throttling',
    '--disable-renderer-backgrounding',
    '--force-device-scale-factor=1',
    ...(headed ? [] : ['about:blank'])
  ];
  if (!CHROME) {
    throw new Error('No Chromium/Chrome found. Set DOFUS_CHROME or install chromium/google-chrome-stable.');
  }
  log('launching ' + CHROME + ' ' + args.join(' '));
  const child = spawn(CHROME, args, { stdio: ['ignore', 'ignore', 'pipe'] });
  child.stderr.on('data', (c) => log('chrome: ' + String(c).trim()));
  const shutdown = async () => {
    if (bridgeServer) {
      try { await new Promise((resolve) => bridgeServer.close(resolve)); } catch (e) {}
      bridgeServer = null;
    }
    clearPublishedPort();
    if (child.exitCode === null) { try { child.kill('SIGTERM'); } catch (e) {} }
    try { fs.closeSync(logFd); } catch (e) {}
  };
  process.on('SIGINT', () => { shutdown().then(() => process.exit(0)); });
  process.on('SIGTERM', () => { shutdown().then(() => process.exit(0)); });

  await waitForCdp();
  const tabs = await getJson(`http://127.0.0.1:${CDP_PORT}/json/list`);
  const tab = tabs.find((t) => t.type === 'page');
  if (!tab) throw new Error('no CDP page target');
  const ws = new WebSocket(tab.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => {
    ws.addEventListener('open', resolve, { once: true });
    ws.addEventListener('error', reject, { once: true });
  });
  let id = 0;
  const pending = new Map();
  ws.addEventListener('message', (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.id && pending.has(msg.id)) {
      const { resolve, reject } = pending.get(msg.id);
      pending.delete(msg.id);
      if (msg.error) reject(new Error(JSON.stringify(msg.error))); else resolve(msg.result);
      return;
    }
    if (msg.method === 'Runtime.consoleAPICalled') {
      const text = (msg.params.args || []).map((a) => a.value || a.description || '').join(' ');
      log(`console.${msg.params.type}: ${String(text).slice(0, 2000)}`);
    }
    if (msg.method === 'Runtime.exceptionThrown') {
      const d = msg.params.exceptionDetails || {};
      log(`exception: ${d.text || ''} ${d.exception && d.exception.description || ''}`.slice(0, 4000));
    }
    if (msg.method === 'Log.entryAdded') {
      const entry = msg.params.entry || {};
      const where = entry.url ? ` (${entry.url})` : '';
      log(`log.${entry.level}: ${entry.text}${where}`.slice(0, 2000));
    }
    if (msg.method === 'Runtime.bindingCalled' && msg.params && msg.params.name === '__linuxHostPostMessage') {
      try {
        const payload = JSON.parse(msg.params.payload || '{}');
        if (payload && payload.type === 'AI_REQUEST') {
          const wantRunning = payload.action === 'start_one';
          log(`linux host AI_REQUEST: ${payload.action}`);
          cmd('Runtime.evaluate', {
            expression: `window.__agent && typeof window.__agent.setAiState === 'function' && window.__agent.setAiState(${wantRunning}, false)`,
            returnByValue: true
          }).catch(() => {});
        }
      } catch (e) {}
    }
  });
  const cmd = (method, params) => new Promise((resolve, reject) => {
    const n = ++id;
    pending.set(n, { resolve, reject });
    ws.send(JSON.stringify({ id: n, method, params: params || {} }));
  });
  await cmd('Runtime.enable');
  await cmd('Runtime.addBinding', { name: '__linuxHostPostMessage' });
  await cmd('Page.enable');
  await cmd('Log.enable');

  await cmd('Page.addScriptToEvaluateOnNewDocument', {
    source: `
      (function() {
        if (!window.chrome) window.chrome = {};
        if (!window.chrome.webview) {
          window.chrome.webview = {
            postMessage: function(msg) {
              try {
                if (typeof window.__linuxHostPostMessage === 'function') {
                  window.__linuxHostPostMessage(typeof msg === 'string' ? msg : JSON.stringify(msg));
                }
              } catch (e) {}
            }
          };
        }
      })();
    `
  });

  // The hook has to exist before any page script runs: the game captures its
  // WebSocket reference at bundle evaluation time. Injecting after navigate (or
  // with Runtime.evaluate) misses the first connection and every early frame.
  const hookSource = renderInject({
    instance: INSTANCE,
    generation: process.env.DOFUS_GENERATION || 'g0',
    clientVersion: process.env.DOFUS_CLIENT_VERSION || 'unknown',
    collector: process.env.DOFUS_CAPTURE_URL || 'http://127.0.0.1:8766',
    pageFrom: process.env.DOFUS_PAGE_FROM || '0',
  });
  await cmd('Page.addScriptToEvaluateOnNewDocument', { source: hookSource });
  log(`hook installed at document start (${hookSource.length} bytes)`);

  log('navigating to ' + PAGE_URL);
  await cmd('Page.navigate', { url: PAGE_URL });

  // Prove the hook is live before pretending to capture. A page that never ran
  // the script is indistinguishable from a quiet session in the wire files.
  let hooked = false;
  for (let i = 0; i < 75; i++) {
    try {
      const r = await cmd('Runtime.evaluate', {
        expression: 'typeof window.__captureStatus === "function" ? window.__captureStatus() : null',
        returnByValue: true,
      });
      const v = r.result && r.result.value;
      if (v && v.instance) {
        hooked = true;
        log('hook verified: ' + JSON.stringify(v));
        break;
      }
    } catch (e) { /* context not ready yet */ }
    await sleep(200);
  }
  if (!hooked) {
    throw new Error('capture hook never installed in the page (window.__captureStatus missing); '
      + 'refusing to run a capture that records nothing');
  }

  if (AGENT_BRIDGE) {
    await waitForAgentBus(cmd);
    await startAgentBridge(cmd);
  }

  const statusTimer = setInterval(async () => {
    try {
      const r = await cmd('Runtime.evaluate', {
        expression: 'window.__captureStatus ? JSON.stringify(window.__captureStatus()) : "no-hook"',
        returnByValue: true
      });
      log('status: ' + (r.result && r.result.value));
    } catch (e) { log('status error: ' + e.message); }
  }, 30000);

  if (DURATION_MS > 0) {
    setTimeout(async () => {
      log('duration elapsed, stopping');
      clearInterval(statusTimer);
      await shutdown();
      process.exit(0);
    }, DURATION_MS);
  }
}

main().catch((e) => { log('FATAL: ' + e.stack || e.message); process.exit(1); });
