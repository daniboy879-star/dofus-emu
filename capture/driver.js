#!/usr/bin/env node
'use strict';

// Chromium launcher + CDP observer. It never injects game commands; it installs
// the passive capture hook at document start, then only navigates, watches
// console/exceptions and reports the hook's status.

const { spawn } = require('child_process');
const fs = require('fs');
const path = require('path');
const http = require('http');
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

async function main() {
  fs.mkdirSync(PROFILE, { recursive: true });
  const headed = /^(0|false|no)$/i.test(process.env.DOFUS_HEADLESS || '') || /^(1|true|yes)$/i.test(process.env.DOFUS_HEADED || '');
  const args = [
    ...(headed ? [] : ['--headless=new']),
    `--remote-debugging-port=${CDP_PORT}`,
    `--user-data-dir=${PROFILE}`,
    '--no-sandbox',
    '--disable-dev-shm-usage',
    ...(headed ? [] : ['--disable-gpu', '--use-gl=swiftshader']),
    '--window-size=1280,720',
    '--autoplay-policy=no-user-gesture-required',
    '--no-first-run',
    '--no-default-browser-check',
    '--disable-background-timer-throttling',
    '--disable-renderer-backgrounding',
    '--force-device-scale-factor=1',
    'about:blank'
  ];
  if (!CHROME) {
    throw new Error('No Chromium/Chrome found. Set DOFUS_CHROME or install chromium/google-chrome-stable.');
  }
  log('launching ' + CHROME + ' ' + args.join(' '));
  const child = spawn(CHROME, args, { stdio: ['ignore', 'ignore', 'pipe'] });
  child.stderr.on('data', (c) => log('chrome: ' + String(c).trim()));
  const shutdown = async () => {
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
      log(`log.${msg.params.entry.level}: ${msg.params.entry.text}`.slice(0, 2000));
    }
  });
  const cmd = (method, params) => new Promise((resolve, reject) => {
    const n = ++id;
    pending.set(n, { resolve, reject });
    ws.send(JSON.stringify({ id: n, method, params: params || {} }));
  });
  await cmd('Runtime.enable');
  await cmd('Page.enable');
  await cmd('Log.enable');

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
