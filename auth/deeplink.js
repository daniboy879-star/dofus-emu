#!/usr/bin/env node
'use strict';

// Open an OAuth URL in headless Chromium and capture the deeplink code.
// Only observes navigation; it sends no game traffic.

const { spawn } = require('child_process');
const fs = require('fs');
const path = require('path');
const http = require('http');

const ROOT = path.resolve(__dirname, '..');
const AUTH_URL = process.env.DOFUS_AUTH_URL;
const CDP_PORT = parseInt(process.env.DOFUS_AUTH_CDP_PORT || '9224', 10);
const CHROME = process.env.DOFUS_CHROME || '/usr/bin/chromium';
const PROFILE = process.env.DOFUS_AUTH_PROFILE || path.join(ROOT, 'capture', 'profile', 'auth');
const TIMEOUT_MS = parseInt(process.env.DOFUS_AUTH_TIMEOUT_MS || '60000', 10);
if (!AUTH_URL) { console.error('DOFUS_AUTH_URL is required'); process.exit(2); }
fs.mkdirSync(PROFILE, { recursive: true });

const get = (url) => new Promise((resolve, reject) => {
  http.get(url, (r) => { let b = ''; r.on('data', c => b += c); r.on('end', () => { try { resolve(JSON.parse(b)); } catch (e) { reject(e); } }); }).on('error', reject);
});
const sleep = ms => new Promise(r => setTimeout(r, ms));

async function main() {
  const args = ['--headless=new', `--remote-debugging-port=${CDP_PORT}`, `--user-data-dir=${PROFILE}`,
    '--no-sandbox', '--disable-dev-shm-usage', '--disable-gpu', '--use-gl=swiftshader',
    '--window-size=1280,720', '--no-first-run', '--no-default-browser-check', 'about:blank'];
  const child = spawn(CHROME, args, { stdio: ['ignore', 'ignore', 'pipe'] });
  child.stderr.on('data', () => {});
  let version = null;
  for (let i = 0; i < 100 && !version; i++) {
    try { version = await get(`http://127.0.0.1:${CDP_PORT}/json/version`); } catch (e) { await sleep(200); }
  }
  const tabs = await get(`http://127.0.0.1:${CDP_PORT}/json/list`);
  const tab = tabs.find(t => t.type === 'page');
  const ws = new WebSocket(tab.webSocketDebuggerUrl);
  await new Promise((res, rej) => { ws.addEventListener('open', res, {once:true}); ws.addEventListener('error', rej, {once:true}); });
  let id = 0;
  const pending = new Map();
  let found = null;
  let lastUrl = 'about:blank';
  const cmd = (method, params) => new Promise((resolve, reject) => {
    const n = ++id; pending.set(n, {resolve, reject}); ws.send(JSON.stringify({id:n, method, params: params||{}}));
  });
  ws.addEventListener('message', ev => {
    const m = JSON.parse(ev.data);
    if (m.id && pending.has(m.id)) {
      const p = pending.get(m.id); pending.delete(m.id);
      m.error ? p.reject(new Error(JSON.stringify(m.error))) : p.resolve(m.result);
      return;
    }
    const candidates = [];
    if (m.method === 'Network.requestWillBeSent') candidates.push(m.params.request.url, m.params.redirectResponse && m.params.redirectResponse.url);
    if (m.method === 'Network.responseReceived') candidates.push(m.params.response.url);
    if (m.method === 'Page.frameRequestedNavigation') candidates.push(m.params.url);
    if (m.method === 'Page.navigatedWithinDocument') candidates.push(m.params.url);
    for (const u of candidates) {
      if (!u) continue;
      lastUrl = u;
      if (/^dofustouch:\/\/authorized/i.test(u) || u.includes('/login-authorized')) found = u;
    }
  });
  await cmd('Network.enable');
  await cmd('Page.enable');
  await cmd('Runtime.enable');
  await cmd('Page.navigate', { url: AUTH_URL });

  const deadline = Date.now() + TIMEOUT_MS;
  while (!found && Date.now() < deadline) {
    try {
      const r = await cmd('Runtime.evaluate', { expression: 'location.href', returnByValue: true });
      if (r.result && r.result.value && r.result.value !== 'about:blank') lastUrl = r.result.value;
    } catch (e) {
        // Log deeplink read error but continue polling
        console.warn(`Error reading deeplink: ${e && e.message || e}`);
    }
    await sleep(500);
  }
  console.log(JSON.stringify({ found, lastUrl }));
  try { child.kill('SIGTERM'); } catch (e) {}
}
main().catch(e => { console.error('FATAL ' + (e.stack || e.message)); process.exit(1); });
