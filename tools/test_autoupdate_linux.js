'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const { test } = require('node:test');
const { createUpdater } = require('./autoupdate-linux');

const manifest = JSON.parse(fs.readFileSync(path.join(__dirname, 'testdata', 'updater-release.json'), 'utf8'));
const versions = Object.fromEntries(Object.values(manifest.files).map(row => [row.filename, row.version]));
const SCRIPT = 'build/script.js';
const CSS = 'build/styles-native.css';
const SVG = 'assets/ui/menu.svg';
const BACKUP = 'build/script.js.bak';
const RECEIPT = 'client_version.json';
const script = Buffer.alloc(1024 * 1024, 32);
script.write('/* synthetic release fixture */');
const assets = {
  [SCRIPT]: script, [CSS]: Buffer.from('/* release fixture CSS */'.padEnd(201, ' ')),
  [SVG]: Buffer.from('<svg xmlns="http://www.w3.org/2000/svg"></svg>'),
};

function put(dir, name, bytes) {
  const dest = path.join(dir, name);
  fs.mkdirSync(path.dirname(dest), { recursive: true });
  fs.writeFileSync(dest, bytes);
}

function fixture(t, stamp = versions) {
  const repo = fs.mkdtempSync(path.join(os.tmpdir(), 'bundle-release-test-'));
  t.after(() => fs.rmSync(repo, { recursive: true, force: true }));
  const dirs = ['client/www', 'desktop/client/www'].map(dir => path.join(repo, dir));
  for (const dir of dirs) {
    put(dir, RECEIPT, JSON.stringify(stamp));
    for (const [name, bytes] of Object.entries(assets)) put(dir, name, bytes);
  }
  const requests = [];
  const env = { manifest, assets: { ...assets }, prepared: 0 };
  const fetch = async url => {
    const name = new URL(url).pathname.slice(1);
    requests.push(name);
    if (name === 'manifest.json') return Buffer.from(env.manifestRaw ?? JSON.stringify(env.manifest));
    const asset = env.assets[name];
    if (asset instanceof Error) throw asset;
    assert.ok(Buffer.isBuffer(asset), 'fixture includes requested asset');
    return asset;
  };
  const updater = createUpdater({ root: repo, fetch, prepareScript: (_repo, _work, bytes) => {
    env.prepared++;
    return bytes;
  } });
  return { ...updater, repo, dirs, requests, env };
}

test('checks both receipts and files, including an extra asset and metadata in a different order', async t => {
  const f = fixture(t, { [SCRIPT]: versions[SCRIPT], [CSS]: 'OldCss45' });
  for (const dir of f.dirs) fs.unlinkSync(path.join(dir, SVG));
  assert.deepEqual((await f.checkForUpdate()).changed, [CSS, SVG]);
  const result = await f.applyUpdate();
  assert.equal(result.updated, true);
  assert.deepEqual(result.changed, [CSS, SVG]);
  for (const dir of f.dirs) {
    assert.deepEqual(JSON.parse(fs.readFileSync(path.join(dir, RECEIPT))), versions);
    assert.deepEqual(fs.readFileSync(path.join(dir, SVG)), assets[SVG]);
  }
  assert.equal(f.env.prepared, 0);
  assert.equal((await f.checkForUpdate()).updateAvailable, false);
  fs.unlinkSync(path.join(f.dirs[1], SVG));
  assert.deepEqual((await f.checkForUpdate()).changed, [SVG]);
});

test('repairs disagreement between ordinary files or receipts in the secondary root', async t => {
  const f = fixture(t);
  put(f.dirs[1], RECEIPT, JSON.stringify({ ...versions, [SVG]: 'old' }));
  assert.deepEqual((await f.checkForUpdate()).changed, [SVG]);
  put(f.dirs[1], RECEIPT, JSON.stringify(versions));
  put(f.dirs[1], CSS, Buffer.from('/* different same-length CSS */'.padEnd(201, ' ')));
  assert.deepEqual((await f.checkForUpdate()).changed, [CSS]);
  await f.applyUpdate();
  assert.deepEqual(fs.readFileSync(path.join(f.dirs[1], CSS)), assets[CSS]);
});

test('CSS-only releases do not download a script or replace its pristine backup', async t => {
  const f = fixture(t);
  put(f.dirs[1], BACKUP, 'existing pristine fixture');
  f.env.manifest = { files: { ...versions, [CSS]: 'css-only' } };
  const result = await f.applyUpdate();
  assert.deepEqual(result.changed, [CSS]);
  assert.deepEqual(f.requests, ['manifest.json', CSS, 'manifest.json']);
  assert.equal(f.env.prepared, 0);
  assert.equal(fs.readFileSync(path.join(f.dirs[1], BACKUP), 'utf8'), 'existing pristine fixture');
});

test('supports either existing www without creating the other installation', async t => {
  for (const keep of [0, 1]) {
    const f = fixture(t);
    const existing = f.dirs[keep];
    const missing = f.dirs[1 - keep];
    fs.rmSync(missing, { recursive: true });
    fs.unlinkSync(path.join(existing, SCRIPT));
    assert.deepEqual((await f.checkForUpdate()).changed, [SCRIPT]);
    assert.deepEqual((await f.applyUpdate()).changed, [SCRIPT]);
    assert.equal(fs.existsSync(missing), false);
    assert.deepEqual(fs.readFileSync(path.join(existing, SCRIPT)), script);
    assert.equal(f.env.prepared, keep);
    assert.equal((await f.checkForUpdate()).updateAvailable, false);
  }
});

test('a failed or invalid later download retains both previous releases and retries cleanly', async t => {
  const f = fixture(t);
  f.env.manifest = { files: [ { version: 'second-JS', filename: SCRIPT },
    { filename: CSS, version: 'second-CSS' }, { filename: SVG, version: versions[SVG] } ] };
  const previous = fs.readFileSync(path.join(f.dirs[0], RECEIPT));
  const nextScript = Buffer.from(script);
  nextScript.write('/* newer synthetic script */');
  f.env.assets[SCRIPT] = nextScript;
  put(f.dirs[1], BACKUP, 'old pristine copy');
  for (const failure of [new Error('fixture download interrupted'), Buffer.from('<html>error</html>'.padEnd(220, ' '))]) {
    f.env.assets[CSS] = failure;
    await assert.rejects(f.applyUpdate());
    for (const dir of f.dirs) {
      assert.deepEqual(fs.readFileSync(path.join(dir, RECEIPT)), previous);
      assert.deepEqual(fs.readFileSync(path.join(dir, SCRIPT)), script);
      assert.deepEqual(fs.readFileSync(path.join(dir, CSS)), assets[CSS]);
    }
    assert.equal(fs.readFileSync(path.join(f.dirs[1], BACKUP), 'utf8'), 'old pristine copy');
  }
  f.env.assets[CSS] = assets[CSS];
  await f.applyUpdate();
  assert.deepEqual(fs.readFileSync(path.join(f.dirs[1], BACKUP)), nextScript);
  assert.equal((await f.checkForUpdate()).updateAvailable, false);
});

test('does not stamp unversioned bytes when the remote release changes mid-download', async t => {
  const f = fixture(t);
  let reads = 0;
  const first = { ...versions, [CSS]: 'intermediate' };
  const next = { ...versions, [CSS]: 'complete' };
  Object.defineProperty(f.env, 'manifest', {
    configurable: true, get() { return { files: ++reads === 1 ? first : next }; },
  });
  f.env.assets[CSS] = Buffer.from('/* new fixture */'.padEnd(240, ' '));
  await assert.rejects(f.applyUpdate(), /changed during download/);
  for (const dir of f.dirs) {
    assert.deepEqual(fs.readFileSync(path.join(dir, CSS)), assets[CSS]);
    assert.deepEqual(JSON.parse(fs.readFileSync(path.join(dir, RECEIPT))), versions);
  }
  // An equivalent array manifest with different entry and field order is the same release.
  Object.defineProperty(f.env, 'manifest', {
    get() { return ++reads % 2 ? { files: next } : Object.entries(next).reverse()
      .map(([filename, version]) => ({ version, filename })); },
  });
  assert.deepEqual((await f.applyUpdate()).changed, [CSS]);
  for (const dir of f.dirs) assert.deepEqual(JSON.parse(fs.readFileSync(path.join(dir, RECEIPT))), next);
});

test('rejects conflicting names, reserved local files and invalid versions before fetching any assets', async t => {
  const f = fixture(t);
  for (const files of [
    {}, [{ filename: RECEIPT, version: '1' }], [{ filename: BACKUP, version: '1' }],
    [{ filename: SVG, version: '' }], [{ filename: SVG, version: 'A' }, { filename: SVG.toUpperCase(), version: 'B' }],
    [{ filename: 'assets/menu', version: '1' }, { filename: 'assets/menu/info', version: '1' }],
  ]) {
    f.env.manifest = { files };
    await assert.rejects(f.applyUpdate());
  }
  f.env.manifestRaw = '{"files":{"one":{"filename":"assets/a","version":"v1","version":"v2"}}}';
  await assert.rejects(f.applyUpdate(), /Duplicate JSON/);
  assert.ok(f.requests.every(name => name === 'manifest.json'));
});

test('a linked destination is refused without modifying its target', async t => {
  const f = fixture(t);
  const dest = path.join(f.dirs[0], SVG);
  fs.unlinkSync(dest);
  const unrelated = path.join(f.repo, 'unrelated-fixture');
  fs.writeFileSync(unrelated, 'old fixture');
  fs.symlinkSync(unrelated, dest);
  await assert.rejects(f.applyUpdate(), /ordinary file/);
  assert.equal(fs.readFileSync(unrelated, 'utf8'), 'old fixture');
});

test('defers for a live shared lease or an unfinished desktop/Python transaction', async t => {
  const f = fixture(t);
  const dir = f.dirs[1];
  const lease = '.client-update-lock/' + process.pid + '-12345678-0000-4000-8000-123456789012';
  put(dir, lease, '');
  await assert.rejects(f.applyUpdate(), /already running/);
  assert.equal(fs.existsSync(path.join(f.dirs[0], '.client-update-lock')), false);
  fs.rmSync(path.join(dir, '.client-update-lock'), { recursive: true });
  put(dir, '.client-bundle-update/pending.json', '{}');
  await assert.rejects(f.applyUpdate(), /unfinished transaction/);
  fs.rmSync(path.join(dir, '.client-bundle-update'), { recursive: true });
  fs.mkdirSync(path.join(dir, '.client-update-python'));
  await assert.rejects(f.applyUpdate(), /unfinished transaction/);
  assert.equal(f.requests.length, 0);
});

test('recovers a process killed between receipt replacements before accepting another release', async t => {
  const f = fixture(t);
  const child = `
    const fs = require('node:fs'), path = require('node:path');
    const { createUpdater } = require(process.argv[1]);
    const repo = process.argv[2], versions = JSON.parse(process.argv[3]);
    const css = '/* started transaction */'.padEnd(250, ' ');
    const rename = fs.renameSync;
    fs.renameSync = (src, dest) => {
      rename(src, dest);
      if (dest === path.join(repo, 'client/www/client_version.json')) process.exit(91);
    };
    createUpdater({ root: repo, fetch: async url => new URL(url).pathname === '/manifest.json'
      ? Buffer.from(JSON.stringify({ files: { ...versions, 'build/styles-native.css': 'temporary' } })) : Buffer.from(css)
    }).applyUpdate().catch(e => { console.error(e); process.exit(2); });
  `;
  const proc = spawnSync(process.execPath, ['-e', child, require.resolve('./autoupdate-linux'), f.repo, JSON.stringify(versions)]);
  assert.equal(proc.status, 91, String(proc.stderr));
  assert.equal((await f.checkForUpdate()).updateAvailable, true);
  // The available release is still the previous one. Recovery alone restores it.
  assert.equal((await f.applyUpdate()).updated, false);
  for (const dir of f.dirs) {
    assert.deepEqual(fs.readFileSync(path.join(dir, CSS)), assets[CSS]);
    assert.deepEqual(JSON.parse(fs.readFileSync(path.join(dir, RECEIPT))), versions);
    assert.equal(fs.existsSync(path.join(dir, '.client-update-work')), false);
  }
});
