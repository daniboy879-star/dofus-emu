'use strict';

const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const root = path.resolve(__dirname, '..');
const rules = JSON.parse(fs.readFileSync(path.join(root, 'tools/patch-rules.json'), 'utf8')).rules;
const guarded = [25, 26].map(id => rules.find(rule => rule.id === id));
assert(guarded.every(Boolean), 'both loading rules must be shipped to the runtime updater');

function world(options = {}) {
  const calls = { json: [], metadata: [], themes: [], render: [], loaded: [], disconnect: [], unlocks: [], errors: [], fades: [] };
  const timers = new Map();
  let now = 0, nextTimer = 1;
  const setTimeout = (fn, delay) => { const id = nextTimer++; timers.set(id, { fn, at: now + delay }); return id; };
  const clearTimeout = id => timers.delete(id);
  function advance(ms) {
    const target = now + ms;
    while (true) {
      const due = [...timers].filter(([, timer]) => timer.at <= target).sort((a, b) => a[1].at - b[1].at)[0];
      if (!due) break;
      timers.delete(due[0]); now = due[1].at; due[1].fn();
    }
    now = target;
  }
  const foreground = { locked: true, show() {}, unlock(name) { calls.unlocks.push(name); this.locked = false; } };
  const context = {
    s: function Engine() {}, I: null, z: null, setTimeout, clearTimeout,
    console: { warn() {}, error(...args) { calls.errors.push(args); } },
    window: { foreground, dofus: { disconnect: reason => calls.disconnect.push(reason) } },
    r: { MAP_PATH: 'maps/', DEFAULT_TACTICAL_THEME_MAP: 1, EMPTY_JSON: {} },
    o: (map, obstacle) => ({ ...map, ...obstacle }), a: (map, obstacle) => ({ ...map, ...obstacle }),
    M: { unlockMessages() {} }, O: { checkNonUsedDeepLink() {} },
    c: { fillPathGrid() { if (options.gridError) throw new Error('grid unavailable'); } },
    d: { loadJson(url, cb) {
      if (options.jsonError) throw new Error('JSON loader failed');
      calls.json.push({ url, cb });
      if (!options.deferJson) {
        const data = { id: Number(/(\d+)\.json/.exec(url)[1]), cells: [1], midgroundLayer: {}, atlasLayout: {} };
        cb(data); if (options.duplicateJson) cb(data);
      }
    } },
    p: { getDataMap(_name, _ids, _unused, cb) {
      calls.metadata.push(cb);
      if (!options.deferMetadata) cb(null, { 7: { mapId: 1 } });
    } },
    l: { series(tasks, done) {
      let index = 0;
      function next(error) {
        if (error || index === tasks.length) { done(error); return; }
        let called = false;
        tasks[index++](error => {
          assert.equal(called, false, 'a vendor series callback cannot be called twice');
          called = true; next(error);
        });
      }
      next();
    } }
  };
  vm.createContext(context);
  vm.runInContext(guarded.map(rule => rule.new).join(';'), context);
  const self = Object.assign(Object.create(context.s.prototype), {
    _mapLoadingMessage: null, _isMapLoading: false, _waitingForMessage: true,
    _loadingFadeInTransitionRunning: true, interactiveBlink: false,
    releaseMap() {}, _updateMapInfoData() {}, highlightInteractivesWithDifferentType() {},
    emit(name, message) {
      if (name === 'mapLoaded') {
        calls.loaded.push(context.I);
        if (options.onLoaded) options.onLoaded(context.I);
      }
    },
    actorManager: { paused: false, userActor: { moving: false, staticAnim() {} },
      pause() { this.paused = true; }, unpause() { this.paused = false; }, updateMapInfoData() {} },
    tacticalMode: { loadThemeMapForMap(_theme, _map, _cells, cb) {
      calls.themes.push(cb);
      if (options.themeError) throw new Error('theme unavailable');
      if (!options.deferTheme) { cb(); if (options.duplicateTheme) cb(); }
    } },
    mapRenderer: { setMap(job, cb) {
      calls.render.push({ job, cb });
      if (options.renderError) throw new Error('renderer failed');
      if (!options.deferRender) cb();
    } },
    _runLoadingFadeOutTransition() {
      calls.fades.push(context.I);
      if (options.fadeError) throw new Error('fade failed');
    }
  });
  function start(id = 42) {
    foreground.locked = true;
    self._mapLoadingMessage = { mapId: id, obstacleMapId: 0, tacticalModeId: 7 };
    self._startLoading();
  }
  function answerJson(index, data) {
    calls.json[index].cb(data === undefined ? { id: Number(/(\d+)\.json/.exec(calls.json[index].url)[1]), cells: [1] } : data);
  }
  function released() {
    assert.equal(self._isMapLoading, false);
    assert.equal(self.actorManager.paused, false);
    assert.equal(foreground.locked, false);
    assert.equal(context.I, null);
    assert.equal(context.z, null);
  }
  return { self, context, calls, options, foreground, start, answerJson, advance, released };
}

test('healthy loading completes once and cancels fallback timers', () => {
  const w = world({ duplicateJson: true, duplicateTheme: true });
  w.start(); w.advance(5000);
  assert.deepEqual(w.calls.loaded, [42]);
  assert.equal(w.calls.render.length, 1);
  assert.equal(w.calls.disconnect.length, 0);
  w.released();
});

test('a stalled theme advances once and ignores its late callback', () => {
  const w = world({ deferTheme: true });
  w.start(); w.advance(1000);
  w.calls.themes[0](); w.calls.themes[0](); w.advance(3000);
  assert.deepEqual(w.calls.loaded, [42]);
  assert.equal(w.calls.render.length, 1);
  w.released();
});

test('series timeout uses only valid map data and ignores late metadata', () => {
  const w = world({ deferMetadata: true });
  w.start(); w.advance(2500);
  assert.deepEqual(w.calls.loaded, [42]);
  w.calls.metadata[0](null, { 7: { mapId: 1 } });
  assert.equal(w.calls.themes.length, 0);
  assert.equal(w.calls.render.length, 1);
  w.released();
});

test('JSON timeout releases the failed load without inventing a mapLoaded event', () => {
  const w = world({ deferJson: true });
  w.start(); w.advance(2500); w.answerJson(0);
  assert.equal(w.calls.render.length, 0);
  assert.equal(w.calls.loaded.length, 0);
  assert.deepEqual(w.calls.disconnect, ['ASSET_MISSING']);
  w.released();
});

test('null, empty and wrong-map responses never reach the renderer', () => {
  for (const data of [null, {}, { id: 99, cells: [1] }, { id: 42 }]) {
    const w = world({ deferJson: true });
    w.start(); w.answerJson(0, data); w.advance(5000);
    assert.equal(w.calls.render.length, 0);
    assert.equal(w.calls.loaded.length, 0);
    w.released();
  }
});

test('a superseded loader cannot release or render over the newer pending map', () => {
  const w = world({ deferJson: true });
  w.start(42); w.start(43); w.answerJson(0);
  assert.equal(w.context.I, 43);
  assert.equal(w.self._isMapLoading, true);
  assert.equal(w.foreground.locked, true);
  w.answerJson(1); w.advance(5000);
  assert.deepEqual(w.calls.loaded, [43]);
  w.released();
});

test('a completed stale renderer releases its job so the next map can render', () => {
  const w = world({ deferRender: true });
  w.start(42);
  w.options.deferJson = true; w.start(43);
  w.calls.render[0].cb();
  assert.equal(w.context.I, 43);
  assert.equal(w.context.z, null);
  assert.equal(w.self._isMapLoading, true);
  w.options.deferRender = false; w.answerJson(1);
  assert.deepEqual(w.calls.loaded, [43]);
  w.released();
});

test('queued newer render runs once; duplicate older completion cannot clear it', () => {
  const w = world({ deferRender: true });
  w.start(42); w.start(43);
  w.calls.render[0].cb(); w.calls.render[0].cb();
  assert.equal(w.calls.render.length, 2);
  assert.equal(w.context.I, 43);
  w.calls.render[1].cb(); w.calls.render[1].cb();
  assert.deepEqual(w.calls.loaded, [43]);
  w.released();
});

test('reentrant mapLoaded handlers cannot have their new map state cleared', () => {
  const w = world();
  w.options.onLoaded = id => { if (id === 42) { w.options.deferJson = true; w.start(43); } };
  w.start(42);
  assert.equal(w.context.I, 43);
  assert.equal(w.self._isMapLoading, true);
  // The real fade method cancels this._transitionWatchdog and removes the
  // transition graphic. Old completion must not fade the newer loading map.
  assert.deepEqual(w.calls.fades, []);
  w.answerJson(1);
  assert.deepEqual(w.calls.loaded, [42, 43]);
  assert.deepEqual(w.calls.fades, [43]);
  w.released();
});

test('loader and rendering exceptions release locks even if fading also fails', () => {
  for (const failure of ['jsonError', 'renderError', 'gridError']) {
    const w = world({ [failure]: true, fadeError: true });
    assert.doesNotThrow(() => w.start());
    w.advance(5000);
    assert.equal(w.calls.loaded.length, 0, failure);
    assert(w.calls.errors.length > 0);
    w.released();
  }
});

test('both shipped bundles carry the exact tested rules and runtime text rules agree', () => {
  // The bundle half flips while `client-patches.quarantine` exists: the patch set is
  // deliberately off, so the served bundle must NOT carry the rules. Asserting the inverse
  // is stronger than skipping -- a bundle that still contains them was re-patched past the
  // flag, and a half-applied set is worse than none.
  const quarantine = require('./quarantine.js').state();
  for (const tree of ['client/www', 'desktop/client/www']) {
    const bundle = fs.readFileSync(path.join(root, tree, 'build/script.js'), 'utf8');
    for (const rule of guarded) {
      if (quarantine.active) {
        assert.equal(bundle.includes(rule.new), false,
          tree + ' rule ' + rule.id + ' is in a quarantined bundle');
        assert.equal(bundle.includes(rule.old), true,
          tree + ' rule ' + rule.id + ' old text is gone from the vendor bundle');
      } else {
        assert.equal(bundle.split(rule.new).length - 1, 1, tree + ' rule ' + rule.id);
        assert.equal(bundle.includes(rule.old), false, tree + ' old rule ' + rule.id);
      }
    }
  }
  // Git may check this text file out with CRLF on Windows. Normalize record
  // separators only; the decoded rule bytes must still match exactly below.
  const runtime = fs.readFileSync(path.join(root, 'tools/patch-rules.txt'), 'utf8')
    .replace(/\r\n/g, '\n');
  for (const rule of guarded) {
    const section = runtime.split('[' + rule.id + ']\n')[1].split('\n[')[0];
    const encoded = /^new=(.+)$/m.exec(section);
    assert(encoded);
    assert.equal(Buffer.from(encoded[1], 'base64').toString('utf8'), rule.new);
  }
});
