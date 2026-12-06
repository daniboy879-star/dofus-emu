#!/usr/bin/env node
'use strict';

const fs = require('node:fs');
const path = require('node:path');
const https = require('node:https');
const crypto = require('node:crypto');
const { execFileSync } = require('node:child_process');

const ROOT = path.resolve(__dirname, '..');
const LOGIN_HOST = process.env.DOFUS_LOGIN_HOST || 'dt-proxy-production-login.ankama-games.com';
const UA = 'Mozilla/5.0 (Linux; Android 10) AppleWebKit/537.36';
const SCRIPT = 'build/script.js';
const CSS = 'build/styles-native.css';
const BACKUP = 'build/script.js.bak';
const RECEIPT = 'client_version.json';
const WORK = '.client-update-work';
const LOCK = '.client-update-lock';
const OWNER_MARK = 'Dofus bundle updater work v1';
const HOST_FILES = new Set([
  RECEIPT, 'build_stamp.json', 'manifest.json', 'assetsversions.json', BACKUP,
  'standalone.html', 'index.html', 'cordova.js', 'cordova_plugins.js', 'js/autoupdate.js',
  'js/cdn-relay-shim.js', 'js/compat-shim.js', 'js/cordova-standalone-shim.js', 'js/linux-input.js',
]);

function fetchUrl(url, remaining = 5) {
  return new Promise((resolve, reject) => {
    const req = https.get(url, { headers: { 'User-Agent': UA } }, (res) => {
      if (res.statusCode >= 300 && res.statusCode < 400 && res.headers.location) {
        res.resume();
        if (!remaining) return reject(new Error('Too many release redirects'));
        return fetchUrl(new URL(res.headers.location, url), remaining - 1).then(resolve, reject);
      }
      if (res.statusCode !== 200) {
        res.resume();
        return reject(new Error(`HTTP ${res.statusCode} for ${url}`));
      }
      const chunks = [];
      res.on('error', reject);
      res.on('aborted', () => reject(new Error('Incomplete release response')));
      res.on('data', (chunk) => chunks.push(chunk));
      res.on('end', () => resolve(Buffer.concat(chunks)));
    });
    req.setTimeout(10000, () => req.destroy(new Error(`Timeout fetching ${url}`)));
    req.on('error', reject);
  });
}

function checkName(name) {
  if (typeof name !== 'string' || !name || HOST_FILES.has(name.toLowerCase())
      || ([SCRIPT, CSS].includes(name.toLowerCase()) && name !== name.toLowerCase())
      || /[\x00-\x1f\x7f\\:*?"<>|%#]/u.test(name)
      || name.split('/').some(part => !part || part.startsWith('.') || /[. ]$/.test(part)
        || /^(con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³])(?:\.|$)/i.test(part))) {
    throw new Error('Unsupported release asset path');
  }
}

function parseJson(raw) {
  const result = JSON.parse(raw);
  // JSON.parse keeps only the last repeated field. Reject ambiguous receipts and
  // manifests before using that value, including a repeated escaped field name.
  const objects = [];
  for (const [token] of raw.matchAll(/"(?:\\.|[^"\\])*"\s*:?|[{}]/g)) {
    if (token === '{') objects.push(new Set());
    else if (token === '}') objects.pop();
    else if (token.endsWith(':')) {
      const key = JSON.parse(token.slice(0, -1));
      const keys = objects[objects.length - 1];
      if (keys.has(key)) throw new SyntaxError('Duplicate JSON property');
      keys.add(key);
    }
  }
  return result;
}

function parseManifest(raw) {
  const document = parseJson(raw);
  const files = Array.isArray(document) ? document : document?.files;
  if (!files || typeof files !== 'object') throw new Error('Missing release file list');
  const entries = [];
  const folded = new Set();
  for (const [alias, descriptor] of Object.entries(files)) {
    const object = descriptor && typeof descriptor === 'object' && !Array.isArray(descriptor);
    const name = object && Object.hasOwn(descriptor, 'filename') ? descriptor.filename
      : (Array.isArray(files) ? null : alias);
    const version = object ? descriptor.version : descriptor;
    checkName(name);
    if (typeof version !== 'string' || !version.trim() || /[\x00-\x1f\x7f-\x9f]/.test(version)) {
      throw new Error('Invalid release file version');
    }
    const key = name.toLowerCase();
    if (folded.has(key)) throw new Error('Duplicate release asset');
    folded.add(key);
    entries.push([name, version]);
  }
  if (!entries.length) throw new Error('Empty release file list');
  for (const key of folded) {
    const parts = key.split('/');
    for (let i = 1; i < parts.length; i++) {
      if (folded.has(parts.slice(0, i).join('/'))) throw new Error('Conflicting release paths');
    }
  }
  return Object.fromEntries(entries);
}

function info(file) {
  try { return fs.lstatSync(file); }
  catch (e) { if (e.code === 'ENOENT') return null; throw e; }
}

// Check every existing component, including a link at the destination itself.
function inside(root, relative, directory = false) {
  let at = root;
  const parts = relative.split('/');
  for (let i = 0; i < parts.length; i++) {
    at = path.join(at, parts[i]);
    const stat = info(at);
    if (stat && ((directory || i < parts.length - 1) ? !stat.isDirectory() : !stat.isFile())) {
      throw new Error('Bundle destination is not an ordinary ' + (directory ? 'directory' : 'file'));
    }
  }
  return at;
}

function validAsset(name, bytes) {
  const min = name === SCRIPT ? 1024 * 1024 : (name === CSS ? 200 : 1);
  if (bytes.length < min) return false;
  const head = bytes.subarray(0, 512).toString('utf8').trimStart();
  if (/\.(?:js|css|json)$/i.test(name) && head.startsWith('<')) return false;
  return /\.html?$/i.test(name) || !/^<(?:!doctype\s+html\b|html\b)/i.test(head);
}

function readReceipt(dir) {
  const file = inside(dir, RECEIPT);
  if (!info(file)) return {};
  try {
    const stamp = parseJson(fs.readFileSync(file, 'utf8'));
    return stamp && typeof stamp === 'object' && !Array.isArray(stamp) ? stamp : {};
  } catch (e) { if (e instanceof SyntaxError) return {}; throw e; }
}

// A pre-populated directory can replace an empty lock directory, never an occupied one.
// Removing the dead owner's unique marker allows the next process to recover its journal.
function acquire(dir) {
  const lock = path.join(dir, LOCK);
  const candidate = fs.mkdtempSync(path.join(dir, '.client-update-owner-'));
  const owner = process.pid + '-' + crypto.randomUUID();
  fs.writeFileSync(path.join(candidate, owner), '');
  try {
    for (;;) {
      try { fs.renameSync(candidate, lock); break; }
      catch (err) {
        if (!['EEXIST', 'ENOTEMPTY', 'EACCES', 'EPERM'].includes(err.code)) throw err;
        if (!info(lock)?.isDirectory()) throw err;
        const names = fs.readdirSync(lock);
        if (!names.length) {
          try { fs.rmdirSync(lock); }
          catch (e) { if (!['ENOENT', 'ENOTEMPTY', 'EEXIST'].includes(e.code)) throw e; }
          continue;
        }
        const match = /^(\d+)-[0-9a-f-]{36}$/.exec(names[0]);
        if (names.length !== 1 || !match) throw new Error('Unrecognized updater lock');
        try { process.kill(Number(match[1]), 0); }
        catch (e) {
          if (e.code !== 'ESRCH') throw e;
          try { fs.unlinkSync(path.join(lock, names[0])); }
          catch (gone) { if (gone.code !== 'ENOENT') throw gone; }
          continue;
        }
        throw new Error('A bundle update is already running');
      }
    }
  } finally {
    fs.rmSync(candidate, { recursive: true, force: true });
  }
  return () => {
    fs.unlinkSync(path.join(lock, owner));
    try { fs.rmdirSync(lock); } catch (e) { if (!['ENOENT', 'ENOTEMPTY', 'EEXIST'].includes(e.code)) throw e; }
  };
}

function patchScript(repo, work, raw) {
  if (fs.existsSync(path.join(repo, 'client-patches.quarantine'))) return raw;
  // The existing patch command resolves files relative to its own script. Give it
  // a private checkout layout containing only the incoming JS and its pristine copy.
  const sandbox = path.join(work, 'prepare');
  const build = path.join(sandbox, 'desktop', 'client', 'www', 'build');
  const tool = path.join(sandbox, 'tools', 'patch-engine.js');
  fs.mkdirSync(build, { recursive: true });
  fs.mkdirSync(path.dirname(tool), { recursive: true });
  fs.writeFileSync(path.join(build, 'script.js'), raw);
  fs.writeFileSync(path.join(build, 'script.js.bak'), raw);
  try {
    fs.copyFileSync(path.join(repo, 'tools', 'patch-engine.js'), tool);
    execFileSync(process.execPath, [tool], { cwd: sandbox, stdio: 'inherit' });
  } catch (err) {
    console.warn('[autoupdate-linux] patch-engine warning (non-fatal):', err.message);
    return raw;
  }
  return fs.readFileSync(path.join(build, 'script.js'));
}

function workEntries(area) {
  const entries = fs.readdirSync(area);
  const owner = inside(area, 'owner');
  if (entries.length && (!info(owner) || fs.readFileSync(owner, 'utf8') !== OWNER_MARK)) {
    throw new Error('Unrecognized updater working directory');
  }
  return entries;
}

function cleanup(roots) {
  for (const root of roots) {
    const area = inside(root, WORK, true);
    if (!info(area)) continue;
    const entries = workEntries(area);
    for (const entry of entries.filter(name => name !== 'owner')) {
      fs.rmSync(path.join(area, entry), { recursive: true, force: true });
    }
    if (entries.includes('owner')) fs.unlinkSync(path.join(area, 'owner'));
    fs.rmdirSync(area);
  }
}

function restore(repo, roots) {
  for (const root of roots) {
    const area = inside(root, WORK, true);
    if (info(area)) workEntries(area);
  }
  const journals = roots.map(root => inside(root, WORK + '/pending.json')).filter(file => info(file));
  if (journals.length > 1) throw new Error('Conflicting bundle recovery journals');
  const journal = journals[0];
  if (journal) {
    const records = JSON.parse(fs.readFileSync(journal, 'utf8'));
    if (!Array.isArray(records)) throw new Error('Invalid bundle recovery journal');
    const locations = new Map(roots.map(root => [path.relative(repo, root).split(path.sep).join('/'), root]));
    const operations = records.map(({ rootName, name, existed }, index) => {
      if (!locations.has(rootName) || typeof existed !== 'boolean') throw new Error('Invalid bundle recovery record');
      if (name !== BACKUP && name !== RECEIPT) checkName(name);
      const root = locations.get(rootName);
      const dest = inside(root, name);
      const backup = existed ? inside(root, WORK + '/old-' + index) : null;
      if (existed && !info(backup)) throw new Error('Missing bundle recovery copy');
      return { root, dest, existed, backup, index };
    });
    for (const { root, dest, existed, backup, index } of operations) {
      if (existed) {
        // Keep the old copy intact until the whole recovery is complete.
        const next = inside(root, WORK + '/restore-' + index);
        fs.copyFileSync(backup, next);
        fs.renameSync(next, dest);
      } else if (info(dest)) {
        fs.unlinkSync(dest);
      }
    }
    fs.unlinkSync(journal);
  }
  cleanup(roots);
}

function checkOtherUpdates(roots) {
  for (const root of roots) {
    if (info(inside(root, '.client-bundle-update/pending.json'))
        || info(inside(root, '.client-update-python', true))) {
      throw new Error('Another bundle updater has an unfinished transaction');
    }
  }
}

function createUpdater({ root = ROOT, fetch = fetchUrl, prepareScript = patchScript } = {}) {
  const repo = fs.realpathSync(root);
  const roots = () => {
    const dirs = ['client/www', 'desktop/client/www']
      .map(rel => inside(repo, rel, true)).filter(dir => info(dir));
    if (!dirs.length) throw new Error('Missing client bundle directories');
    return dirs;
  };
  const base = 'https://' + LOGIN_HOST + '/';
  let active = null;

  async function releaseManifest() {
    const raw = await fetch(base + 'manifest.json');
    return parseManifest(raw.toString('utf8'));
  }

  async function inspect(dirs) {
    checkOtherUpdates(dirs);
    const remote = await releaseManifest();
    const receipts = dirs.map(readReceipt);
    const changed = [];
    for (const [name, version] of Object.entries(remote)) {
      let first;
      let differs = false;
      for (let i = 0; i < dirs.length; i++) {
        const target = inside(dirs[i], name);
        if (!info(target) || receipts[i][name] !== version) { differs = true; continue; }
        const bytes = fs.readFileSync(target);
        if (!validAsset(name, bytes) || (first && !bytes.equals(first))) differs = true;
        first = bytes;
      }
      if (differs) changed.push(name);
    }
    const extra = receipts.some(r => Object.keys(r).some(key => !Object.hasOwn(remote, key)));
    const pending = dirs.some(dir => info(inside(dir, WORK + '/pending.json')));
    return { updateAvailable: changed.length > 0 || extra || pending, changed, local: receipts[0], remote };
  }

  async function apply() {
    const dirs = roots();
    const releases = [];
    try {
      for (const dir of [...dirs].sort()) releases.push(acquire(dir));
      checkOtherUpdates(dirs);
      restore(repo, dirs);
      const status = await inspect(dirs);
      if (!status.updateAvailable) return { updated: false, changed: [], local: status.local, remote: status.remote };
      const records = [];
      for (const dir of dirs) {
        const area = inside(dir, WORK, true);
        fs.mkdirSync(area);
        fs.writeFileSync(path.join(area, 'owner'), OWNER_MARK);
      }
      function stage(rootIndex, name, bytes) {
        const dir = dirs[rootIndex];
        const dest = inside(dir, name);
        const existed = !!info(dest);
        const index = records.length;
        fs.writeFileSync(inside(dir, WORK + '/next-' + index), bytes);
        if (existed) fs.copyFileSync(dest, inside(dir, WORK + '/old-' + index));
        records.push({ rootName: path.relative(repo, dir).split(path.sep).join('/'), name, existed });
      }
      const journal = inside(dirs[0], WORK + '/pending.json');
      try {
        const desktop = dirs.indexOf(path.join(repo, 'desktop', 'client', 'www'));
        for (const name of status.changed) {
          const raw = await fetch(base + name.split('/').map(encodeURIComponent).join('/'));
          if (!validAsset(name, raw)) throw new Error('Invalid release asset: ' + name);
          let bytes = raw;
          if (name === SCRIPT && desktop >= 0) {
            stage(desktop, BACKUP, raw);
            bytes = prepareScript(repo, path.join(dirs[0], WORK), raw);
            if (!validAsset(name, bytes)) throw new Error('Invalid prepared release asset: ' + name);
          }
          for (let i = 0; i < dirs.length; i++) stage(i, name, bytes);
        }
        // Asset URLs contain no version token. A release may have changed between requests.
        const current = await releaseManifest();
        if (Object.keys(current).length !== Object.keys(status.remote).length
            || Object.entries(current).some(([name, version]) => status.remote[name] !== version)) {
          throw new Error('Remote release changed during download; retry the update');
        }
        const receipt = JSON.stringify(status.remote, null, 2);
        for (let i = 0; i < dirs.length; i++) stage(i, RECEIPT, receipt);
        const fresh = inside(dirs[0], WORK + '/journal.tmp');
        fs.writeFileSync(fresh, JSON.stringify(records));
        fs.renameSync(fresh, journal);
        for (let index = 0; index < records.length; index++) {
          const { rootName, name } = records[index];
          const dir = path.join(repo, rootName);
          const dest = inside(dir, name);
          fs.mkdirSync(path.dirname(dest), { recursive: true });
          fs.renameSync(inside(dir, WORK + '/next-' + index), dest);
        }
        fs.unlinkSync(journal);
      } catch (err) {
        restore(repo, dirs);
        throw err;
      }
      cleanup(dirs);
      return { updated: true, changed: status.changed, local: status.local, remote: status.remote };
    } finally {
      for (const release of releases.reverse()) release();
    }
  }
  return {
    checkForUpdate: async () => { if (active) await active; return inspect(roots()); },
    applyUpdate: () => {
      if (!active) active = apply().finally(() => { active = null; });
      return active;
    },
  };
}

const { checkForUpdate, applyUpdate } = createUpdater();
if (require.main === module) {
  (process.argv.includes('--check') ? checkForUpdate() : applyUpdate())
    .then(res => console.log(JSON.stringify(res, null, 2)))
    .catch(err => { console.error('[autoupdate-linux] Error:', err.message); process.exitCode = 1; });
}

module.exports = { checkForUpdate, applyUpdate, createUpdater };
