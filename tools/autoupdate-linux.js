#!/usr/bin/env node
'use strict';

const fs = require('fs');
const path = require('path');
const https = require('https');
const { execFileSync } = require('child_process');

const ROOT = path.resolve(__dirname, '..');
const DESKTOP_WWW = path.join(ROOT, 'desktop', 'client', 'www');
const CLIENT_WWW = path.join(ROOT, 'client', 'www');
const LOGIN_HOST = process.env.DOFUS_LOGIN_HOST || 'dt-proxy-production-login.ankama-games.com';
const UA = 'Mozilla/5.0 (Linux; Android 10) AppleWebKit/537.36';

function fetchUrl(url) {
  return new Promise((resolve, reject) => {
    const req = https.get(url, { headers: { 'User-Agent': UA } }, (res) => {
      if (res.statusCode >= 300 && res.statusCode < 400 && res.headers.location) {
        return fetchUrl(res.headers.location).then(resolve, reject);
      }
      if (res.statusCode !== 200) {
        res.resume();
        return reject(new Error(`HTTP ${res.statusCode} for ${url}`));
      }
      const chunks = [];
      res.on('data', (c) => chunks.push(c));
      res.on('end', () => resolve(Buffer.concat(chunks)));
    });
    req.setTimeout(10000, () => {
      req.destroy(new Error(`Timeout fetching ${url}`));
    });
    req.on('error', reject);
  });
}

function readLocalVersions() {
  const stampPath = path.join(CLIENT_WWW, 'client_version.json');
  try {
    return JSON.parse(fs.readFileSync(stampPath, 'utf8'));
  } catch (_) {
    return {};
  }
}

function writeLocalVersions(versions) {
  const json = JSON.stringify(versions, null, 2);
  for (const dir of [CLIENT_WWW, DESKTOP_WWW]) {
    if (fs.existsSync(dir)) {
      fs.writeFileSync(path.join(dir, 'client_version.json'), json, 'utf8');
    }
  }
}

function parseManifest(manifestJson) {
  const data = JSON.parse(manifestJson);
  const files = data.files || {};
  const result = {};
  for (const key of Object.keys(files)) {
    const entry = files[key];
    if (entry && entry.filename && entry.version) {
      result[entry.filename] = entry.version;
    }
  }
  return result;
}

async function checkForUpdate() {
  const local = readLocalVersions();
  const raw = (await fetchUrl(`https://${LOGIN_HOST}/manifest.json`)).toString('utf8');
  const remote = parseManifest(raw);
  const changed = Object.keys(remote).filter((f) => local[f] !== remote[f]);
  return {
    updateAvailable: changed.length > 0,
    changed,
    local,
    remote,
  };
}

async function applyUpdate() {
  const status = await checkForUpdate();
  if (!status.updateAvailable) {
    return { updated: false, changed: [], local: status.local, remote: status.remote };
  }

  for (const relPath of status.changed) {
    const buf = await fetchUrl(`https://${LOGIN_HOST}/${relPath}`);
    for (const dir of [DESKTOP_WWW, CLIENT_WWW]) {
      if (fs.existsSync(dir)) {
        const dest = path.join(dir, relPath);
        fs.mkdirSync(path.dirname(dest), { recursive: true });
        fs.writeFileSync(dest, buf);
      }
    }
  }

  writeLocalVersions(status.remote);

  // Re-apply client patches if not quarantined.
  // IMPORTANT: refresh the .bak from the freshly downloaded script.js so the
  // patch engine works on the new build, not a stale backup from a previous run.
  const bakPath = path.join(DESKTOP_WWW, 'build', 'script.js.bak');
  const newScript = path.join(DESKTOP_WWW, 'build', 'script.js');
  if (fs.existsSync(newScript)) {
    fs.copyFileSync(newScript, bakPath);
  }

  const quarantineFile = path.join(ROOT, 'client-patches.quarantine');
  if (!fs.existsSync(quarantineFile)) {
    try {
      execFileSync(process.execPath, [path.join(ROOT, 'tools', 'patch-engine.js')], {
        cwd: ROOT,
        stdio: 'inherit',
      });
    } catch (e) {
      // Patch engine skipping needles is not fatal — the unpatched files still run.
      console.warn('[autoupdate-linux] patch-engine warning (non-fatal):', e.message);
    }
    const patched = path.join(DESKTOP_WWW, 'build', 'script.js');
    const target = path.join(CLIENT_WWW, 'build', 'script.js');
    if (fs.existsSync(patched) && fs.existsSync(path.dirname(target))) {
      fs.copyFileSync(patched, target);
    }
  }

  return { updated: true, changed: status.changed, local: status.local, remote: status.remote };
}

if (require.main === module) {
  const checkOnly = process.argv.includes('--check');
  (checkOnly ? checkForUpdate() : applyUpdate())
    .then((res) => {
      console.log(JSON.stringify(res, null, 2));
    })
    .catch((err) => {
      console.error('[autoupdate-linux] Error:', err.message);
      process.exit(1);
    });
}

module.exports = { checkForUpdate, applyUpdate };
