'use strict';

// Exercise the real Linux HTTP page/bootstrap, then the shipped shims in a VM.
// All network traffic is loopback and updater/CDN responses are inert test data.
const { test, before, after } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { spawn } = require('node:child_process');
const { once } = require('node:events');

const root = path.resolve(__dirname, '..');
const sources = {};
for (const name of ['compat-shim.js', 'cdn-relay-shim.js']) {
  sources[name] = fs.readFileSync(path.join(root, 'client/www/js', name), 'utf8');
  assert.equal(sources[name], fs.readFileSync(path.join(root, 'desktop/client/www/js', name), 'utf8'),
    'both shipped copies of ' + name + ' must agree');
  new vm.Script(sources[name], { filename: name });
}
let child, origin;

before(async () => {
  child = spawn(process.execPath, [path.join(root, 'tools/linux-web-server.js')], {
    cwd: root, env: { ...process.env, DOFUS_WEB_PORT: '0', DOFUS_PROXY_PORT: '8898' },
    stdio: ['ignore', 'pipe', 'pipe']
  });
  origin = await new Promise((resolve, reject) => {
    let output = '';
    const deadline = setTimeout(() => reject(new Error('Linux web server did not start: ' + output)), 5000);
    child.once('error', error => { clearTimeout(deadline); reject(error); });
    child.once('exit', code => { clearTimeout(deadline); reject(new Error('server exited: ' + code + ' ' + output)); });
    child.stdout.on('data', data => {
      output += data;
      const match = /on (http:\/\/127\.0\.0\.1:\d+)\/standalone.html/.exec(output);
      if (match) { clearTimeout(deadline); resolve(match[1]); }
    });
    child.stderr.on('data', data => { output += data; });
  });
});

after(async () => {
  if (child && child.exitCode == null) {
    const exited = once(child, 'exit');
    child.kill();
    await exited;
  }
});

async function page(query = '') {
  const response = await fetch(origin + '/standalone.html' + query);
  assert.equal(response.status, 200);
  assert.match(response.headers.get('cache-control'), /no-store/);
  return response.text();
}

function bootSource(html) {
  const match = /<head><script>([\s\S]*?)<\/script>/.exec(html);
  assert(match, 'the real server must inject configuration first in the head');
  return match[1];
}

function environment(boot = '') {
  const posted = [], requests = [], fetches = [];
  let reloads = 0;
  const noop = () => {};
  const element = { style: {}, appendChild: noop, removeChild: noop, addEventListener: noop,
    setAttribute: noop, querySelector: () => null, children: [], dataset: {} };
  function Xhr() { this.listeners = {}; }
  Xhr.prototype.open = function (method, url) { this.url = url; requests.push(url); };
  Xhr.prototype.setRequestHeader = noop;
  Xhr.prototype.addEventListener = function (type, fn) { this.listeners[type] = fn; };
  Xhr.prototype.send = function () {
    if (this.url.endsWith('/__cdn/__probe')) {
      this.status = 204;
      if (this.onload) this.onload();
    }
  };
  const win = {
    chrome: { webview: { postMessage: message => posted.push(message) } },
    location: { href: origin + '/standalone.html', origin, reload: () => { reloads++; } },
    document: { readyState: 'loading', createElement: () => element, body: element, head: element,
      documentElement: element, addEventListener: noop, querySelector: () => null,
      getElementById: () => null, styleSheets: [] },
    navigator: { onLine: true }, localStorage: { getItem: () => null, setItem: noop, removeItem: noop },
    setTimeout: () => 1, clearTimeout: noop, setInterval: () => 1, clearInterval: noop,
    console: { log: noop, warn: noop, error: noop }, performance: { now: () => 0 },
    addEventListener: noop, removeEventListener: noop, XMLHttpRequest: Xhr,
    Image: function () { this.addEventListener = noop; },
    fetch: (url, options) => {
      fetches.push({ url, options });
      return Promise.resolve({ json: () => Promise.resolve({ updated: true }) });
    },
    URL, Promise, Date, Uint8Array, TextDecoder
  };
  win.window = win; win.self = win; win.top = win; win.document.defaultView = win;
  const context = vm.createContext(win);
  if (boot) vm.runInContext(boot, context, { filename: 'served-linux-bootstrap' });
  function load(name) { vm.runInContext(sources[name], context, { filename: name }); }
  return { win, context, posted, requests, fetches, load, reloads: () => reloads };
}

test('real Linux page supplies per-instance config before input, agent and CDN shims', async () => {
  const html = await page('?agent=1&relayPort=8901&instance=first');
  const boot = bootSource(html);
  const env = environment(boot);
  assert.equal(env.win.__DOFUS_CDN_RELAY.port, 8901);
  assert.equal(env.win.__DOFUS_CDN_RELAY.enabled, true);
  assert.equal(env.win.__DOFUS_INPUT_MODE, 'native');
  assert.equal(env.win.__DOFUS_HOST_CAPABILITIES.clientUpdate, false);
  const inputAt = html.indexOf('src="/js/linux-input.js"');
  const agentAt = html.indexOf('src="/__agent/mobile-disguise.js"');
  const cdnAt = html.indexOf('src="js/cdn-relay-shim.js');
  const bundleAt = html.indexOf('src="build/script.js');
  assert(0 < inputAt && inputAt < agentAt && agentAt < cdnAt && cdnAt < bundleAt);
  const script = await fetch(origin + '/js/linux-input.js');
  assert.equal(script.status, 200, 'the injected adapter must actually be served');
  assert.match(script.headers.get('cache-control'), /no-store/);
  new vm.Script(await script.text());
  const second = environment(bootSource(await page('?relayPort=8902&instance=second')));
  assert.equal(second.win.__DOFUS_CDN_RELAY.port, 8902, 'another page cannot inherit the first instance port');
});

test('browser runner uses its environment port without loading the agent', async () => {
  const html = await page();
  const env = environment(bootSource(html));
  assert.equal(env.win.__DOFUS_CDN_RELAY.port, 8898);
  assert.equal(env.win.__DOFUS_CDN_RELAY.enabled, true);
  assert(!html.includes('src="/__agent/mobile-disguise.js"'));
  assert.match(fs.readFileSync(path.join(root, 'start-linux.sh'), 'utf8'),
    /DOFUS_PROXY_PORT="\$PROXY_PORT" node/, 'runner must pass the relay it actually started');
});

test('invalid explicit relay ports cannot select an environment fallback or inject HTML', async () => {
  for (const value of ['0', '-1', '65536', '8880suffix', '', '</script><script>alert(1)</script>']) {
    const html = await page('?relayPort=' + encodeURIComponent(value));
    const env = environment(bootSource(html));
    assert.equal(env.win.__DOFUS_CDN_RELAY.enabled, false, value);
    assert.equal(env.win.__DOFUS_CDN_RELAY.port, null, value);
    env.load('cdn-relay-shim.js');
    assert.equal(env.requests.length, 0);
    assert.equal(env.win.__DOFUS_CDN_RELAY_SHIM_INSTALLED, undefined);
  }
});

test('configured relay rewrites real shim map XHRs once, absent config can be supplied later', async () => {
  const env = environment();
  env.load('cdn-relay-shim.js');
  assert.equal(env.win.__DOFUS_CDN_RELAY_SHIM_INSTALLED, undefined);
  assert.equal(env.requests.length, 0);
  vm.runInContext(bootSource(await page('?relayPort=8903')), env.context);
  env.load('cdn-relay-shim.js');
  assert.equal(env.win.__DOFUS_CDN_STATS.active, true);
  const open = env.win.XMLHttpRequest.prototype.open;
  env.load('cdn-relay-shim.js');
  assert.equal(env.win.XMLHttpRequest.prototype.open, open, 'a second valid injection must not wrap twice');
  assert.equal(env.requests.filter(url => url.endsWith('/__cdn/__probe')).length, 1);
  const xhr = new env.win.XMLHttpRequest();
  xhr.open('GET', 'https://dofustouch.cdn.ankama.com/assets/test/maps/42.json');
  const rewritten = new URL(env.requests.at(-1));
  assert.equal(rewritten.origin + rewritten.pathname,
    'http://127.0.0.1:8903/__cdn/dofustouch.cdn.ankama.com/assets/test/maps/42.json');
  assert(rewritten.searchParams.has('bv'), 'the existing per-boot cachebuster is preserved');
  xhr.open('GET', 'https://example.invalid/private.json');
  assert.equal(env.requests.at(-1), 'https://example.invalid/private.json', 'non-CDN destinations stay untouched');
});

test('Linux uses the update endpoint even with host messaging; Windows keeps native dispatch', async () => {
  const linux = environment(bootSource(await page('?agent=1')));
  linux.load('compat-shim.js');
  assert(linux.win.__compatShim && linux.win.loader, 'full compat shim parses and initializes');
  linux.win.loader.update();
  assert.equal(linux.fetches.length, 1);
  assert.equal(linux.fetches[0].url, '/__autoupdate');
  assert.equal(linux.fetches[0].options.method, 'POST');
  assert.equal(JSON.parse(linux.fetches[0].options.body).reason, 'LOADER_UPDATE');
  assert.equal(linux.posted.filter(message => message.includes('ANKAMA_UPDATE_REQUEST')).length, 0);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(linux.reloads(), 1);
  const windows = environment();
  windows.load('compat-shim.js');
  windows.win.loader.update();
  assert.equal(windows.fetches.length, 0);
  assert.equal(windows.posted.filter(message => message.includes('ANKAMA_UPDATE_REQUEST')).length, 1);
});
