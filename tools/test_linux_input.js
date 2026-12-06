'use strict';

// Runs the shipped Linux adapter and actual vendor input module without a game
// session. Native WebKit/physical-device validation is a separate integration step.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const root = path.resolve(__dirname, '..');
const adapter = fs.readFileSync(path.join(root, 'client/www/js/linux-input.js'), 'utf8');
const bundle = fs.readFileSync(path.join(root, 'client/www/build/script.js'), 'utf8');
const agent = fs.readFileSync(path.join(root, 'scripts/mobile-disguise.js'), 'utf8');
const moduleStart = bundle.indexOf('function(e,t){var i=!1;"ontouchstart"in window');
const moduleEnd = bundle.indexOf('},function(e,t){', moduleStart);
assert(moduleStart >= 0 && moduleEnd > moduleStart, 'vendor input module must be found in the real bundle');
const inputModule = bundle.slice(moduleStart, moduleEnd + 1);

function environment({ touch = false, pointer = true, mode = 'native' } = {}) {
  const handlers = new Map();
  const received = [];
  class Event {
    constructor(type, init = {}) { Object.assign(this, { type, defaultPrevented: false }, init); }
    preventDefault() { if (this.cancelable) this.defaultPrevented = true; }
  }
  const win = {
    __DOFUS_INPUT_MODE: mode, Event,
    PointerEvent: pointer ? Event : undefined,
    navigator: { maxTouchPoints: touch ? 2 : 0 },
    matchMedia: query => ({ media: query, matches: query === '(pointer: fine)' }),
    addEventListener(type, fn) {
      const values = handlers.get(type) || [];
      values.push(fn); handlers.set(type, values);
    },
    document: { getElementById: () => null, addEventListener() {} },
    Date, console, mod: { exports: {} }
  };
  if (touch) win.ontouchstart = null;
  win.window = win;
  const context = vm.createContext(win);
  const target = {
    dispatchEvent(event) {
      dispatch(event);
      received.push(event);
      return !event.defaultPrevented;
    }
  };
  function dispatch(event) {
    if (!event.target) event.target = target;
    for (const fn of handlers.get(event.type) || []) fn(event);
  }
  function send(type, init = {}) {
    const event = new Event(type, { target, button: 0, buttons: 1, pointerId: 7,
      pointerType: 'mouse', clientX: 180, clientY: 90, cancelable: true, ...init });
    dispatch(event);
    return event;
  }
  function load() {
    vm.runInContext(adapter, context, { filename: 'linux-input.js' });
    vm.runInContext('(' + inputModule + ')(mod, {});', context, { filename: 'vendor-input-module' });
    return win.mod.exports;
  }
  return { win, context, target, send, load, received, handlers };
}

function runAgentInputSections(env) {
  // Execute the relevant original agent sections, including their guards, rather
  // than a duplicate of their logic. The unrelated device/agent services stay off.
  const navStart = agent.indexOf('    const FROZEN_LANGUAGES =');
  const navEnd = agent.indexOf('    try {', navStart);
  const touchStart = agent.indexOf('    if (window.WebGLRenderingContext)');
  const touchEnd = agent.indexOf('    // 7 & 10.', touchStart);
  assert(navStart >= 0 && navEnd > navStart && touchEnd > touchStart);
  Object.assign(env.win, {
    MOBILE_PLATFORM: '', MOBILE_UA: '', MOBILE_APP_VERSION: '',
    _hwSpecs: { cores: 2, ram: 4 }, _appVersion: null, _versionCode: null,
    emptyPluginArray: [], emptyMimeTypeArray: [], connectionObj: {}, fakeBattery: {},
    _instanceHash: 0, falseNative: () => false,
    makeNative: fn => fn,
    defineProp: (object, name, value) => Object.defineProperty(object, name, { value, configurable: true }),
    defineGetters: (object, fields) => Object.keys(fields).forEach(name =>
      Object.defineProperty(object, name, { get: fields[name], configurable: true }))
  });
  vm.runInContext(agent.slice(navStart, navEnd) + agent.slice(touchStart, touchEnd), env.context);
}

test('Linux mouse-only surface keeps native mouse selection and coordinates', () => {
  const env = environment();
  const matchMedia = env.win.matchMedia;
  runAgentInputSections(env);
  const input = env.load();
  assert.equal('ontouchstart' in env.win, false);
  assert.equal(env.win.navigator.maxTouchPoints, 0);
  assert.equal(env.win.matchMedia, matchMedia);
  assert.equal(input.events.start, 'mousedown');
  assert.equal(input.getPosition({ type: 'mousedown', clientX: 180, clientY: 90 }).touchCount, 1);
  env.send('mousedown'); env.send('mouseup', { buttons: 0 });
  assert.equal(env.received.length, 0, 'native mouse path needs no synthesized touch stream');
});

test('native ontouchstart surface maps one mouse drag to a balanced vendor touch stream', () => {
  const env = environment({ touch: true });
  const matchMedia = env.win.matchMedia;
  runAgentInputSections(env);
  const input = env.load();
  assert.equal(input.events.start, 'touchstart');
  assert.equal(env.win.navigator.maxTouchPoints, 2);
  assert.equal(env.win.matchMedia, matchMedia);
  env.send('pointerdown');
  env.send('mousedown'); // browser compatibility event must not be translated twice
  const outside = { dispatchEvent() { throw new Error('drag changed its initial target'); } };
  env.send('pointermove', { target: outside, clientX: 200, clientY: 100 });
  env.send('pointerup', { target: outside, clientX: 200, clientY: 100, buttons: 0 });
  env.send('mouseup', { buttons: 0 });
  assert.deepEqual(env.received.map(e => e.type), ['touchstart', 'touchmove', 'touchend']);
  const positions = env.received.map(e => input.getPosition(e));
  assert.deepEqual(positions.map(p => [p.x, p.y, p.touchCount]), [[180, 90, 1], [200, 100, 1], [200, 100, 0]]);
  assert(env.received.every(e => e.target === env.target));
  assert.equal(env.received[2].changedTouches[0].clientX, 200);
});

test('real touch is preserved and never duplicated by compatibility mouse events', () => {
  const env = environment({ touch: true });
  const input = env.load();
  const point = { clientX: 30, clientY: 40, target: env.target };
  env.send('pointerdown', { pointerType: 'touch' });
  const native = env.send('touchstart', { touches: [point, { clientX: 50, clientY: 60 }], changedTouches: [point] });
  assert.equal(input.getPosition(native).touchCount, 2);
  env.send('pointerdown'); // ignore a concurrent mouse during a real touch gesture
  env.send('touchend', { touches: [], changedTouches: [point] });
  env.send('mousedown', { sourceCapabilities: { firesTouchEvents: true } });
  env.send('mouseup', { sourceCapabilities: { firesTouchEvents: true }, buttons: 0 });
  assert.equal(env.received.length, 0);
});

test('native Touch constructors retain modifiers and propagate game cancellation', () => {
  const env = environment({ touch: true });
  env.win.Touch = class Touch { constructor(init) { Object.assign(this, init); } };
  env.win.TouchEvent = class TouchEvent extends env.win.Event {};
  env.load();
  env.win.addEventListener('touchstart', event => event.preventDefault());
  const down = env.send('pointerdown', { ctrlKey: true, shiftKey: true });
  env.send('pointerup', { buttons: 0 });
  assert.equal(down.defaultPrevented, true);
  assert(env.received[0] instanceof env.win.TouchEvent);
  assert(env.received[0].touches[0] instanceof env.win.Touch);
  assert.equal(env.received[0].ctrlKey, true);
  assert.equal(env.received[0].shiftKey, true);
  assert.equal(env.received[1].touches.length, 0);
});

test('pointer cancellation, blur, lost button and secondary pointers cannot leave a held touch', () => {
  const env = environment({ touch: true });
  env.load();
  env.send('pointerdown', { button: 2 });
  env.send('pointerdown', { isPrimary: false });
  assert.equal(env.received.length, 0);
  for (const cancel of ['pointercancel', 'blur', 'pointermove']) {
    env.send('pointerdown');
    env.send('pointermove', { pointerId: 99 });
    env.send(cancel, { buttons: 0 });
    env.send('pointerup', { buttons: 0 });
  }
  assert.deepEqual(env.received.map(e => e.type), [
    'touchstart', 'touchcancel', 'touchstart', 'touchcancel', 'touchstart', 'touchcancel'
  ]);
  assert(env.received.filter(e => e.type === 'touchcancel').every(e => e.touches.length === 0));
});

test('older WebKit mouse fallback filters native-touch compatibility events', () => {
  const env = environment({ touch: true, pointer: false });
  env.load();
  env.send('mousedown'); env.send('mousemove'); env.send('mouseup', { buttons: 0 });
  assert.deepEqual(env.received.map(e => e.type), ['touchstart', 'touchmove', 'touchend']);
  env.received.length = 0;
  const point = { clientX: 180, clientY: 90 };
  env.send('touchstart', { touches: [point], changedTouches: [point] });
  env.send('touchend', { touches: [], changedTouches: [point] });
  env.send('mousedown'); env.send('mouseup', { buttons: 0 });
  env.send('mousedown', { clientX: 500, sourceCapabilities: { firesTouchEvents: true } });
  assert.equal(env.received.length, 0);
  env.send('mousedown', { clientX: 500 }); env.send('mouseup', { clientX: 500, buttons: 0 });
  assert.deepEqual(env.received.map(e => e.type), ['touchstart', 'touchend']);
});

test('adapter is idempotent and Windows retains its existing host input mode', () => {
  const env = environment({ touch: true });
  env.load(); env.load();
  env.send('pointerdown'); env.send('pointerup', { buttons: 0 });
  assert.equal(env.received.length, 2);
  // WebView2ClientForm enables five touch points in WebView2 before navigation.
  const windows = environment({ touch: true });
  windows.win.navigator.maxTouchPoints = 5;
  delete windows.win.__DOFUS_INPUT_MODE;
  runAgentInputSections(windows);
  const input = windows.load();
  assert.equal(windows.win.navigator.maxTouchPoints, 5);
  assert.equal(input.events.start, 'touchstart');
  assert.equal(windows.handlers.size, 0, 'Windows keeps host-native emulation and installs no Linux adapter');
});

test('an unmarked mouse-only host keeps its vendor mouse input', () => {
  const env = environment();
  delete env.win.__DOFUS_INPUT_MODE;
  runAgentInputSections(env);
  assert.equal(env.load().events.start, 'mousedown');
  assert.equal(env.win.navigator.maxTouchPoints, 0);
  assert.equal(env.handlers.size, 0);
});

for (const filename of ['client/www/js/init.js', 'desktop/client/www/js/init.js']) {
  test(filename + ' leaves native input available to the vendor', () => {
    const startup = fs.readFileSync(path.join(root, filename), 'utf8');
    for (const touch of [false, true]) {
      const env = environment({ touch });
      env.win.MouseEvent = class MouseEvent extends env.win.Event {};
      const matchMedia = env.win.matchMedia;
      vm.runInContext(startup, env.context, { filename });
      assert.equal(env.win.matchMedia, matchMedia);
      assert.equal(env.win.navigator.maxTouchPoints, touch ? 2 : 0);
      assert.equal('touches' in env.win.MouseEvent.prototype, false);
      assert.equal(env.load().events.start, touch ? 'touchstart' : 'mousedown');
    }
  });
}
