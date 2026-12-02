#!/usr/bin/env node
'use strict';

const http = require('http');
const fs = require('fs');
const path = require('path');
const { checkForUpdate, applyUpdate } = require('./autoupdate-linux');
const { render: renderInject } = require('../capture/inject.js');

const ROOT = path.resolve(__dirname, '..');
const WWW_DIR = path.join(ROOT, 'client', 'www');
const PORT = parseInt(process.env.DOFUS_WEB_PORT || '8765', 10);

const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'application/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.gif': 'image/gif',
  '.svg': 'image/svg+xml',
  '.ico': 'image/x-icon',
  '.woff': 'font/woff',
  '.woff2': 'font/woff2',
  '.ttf': 'font/ttf',
  '.mp3': 'audio/mpeg',
  '.ogg': 'audio/ogg',
  '.wav': 'audio/wav',
};

let updateInFlight = null;
let pendingOAuthUrl = null;

const server = http.createServer(async (req, res) => {
  const parsedUrl = new URL(req.url || '/', `http://127.0.0.1:${PORT}`);
  const urlPath = parsedUrl.pathname;

  // Early WebAuth initialization can navigate to /undefinedlogin/... or fetch
  // /undefinedtoken/... before Config.webAuth is installed. Send only those
  // malformed auth paths to the real Ankama host; never a general open redirect.
  if (
    urlPath.startsWith('/undefinedlogin/') ||
    urlPath.startsWith('/undefinedregister-direct/') ||
    urlPath.startsWith('/undefinedtoken/')
  ) {
    const target = new URL('https://auth.ankama.com/' + urlPath.slice('/undefined'.length) + parsedUrl.search);
    const defaults = {
      client_id: '18',
      redirect_uri: 'https://dt-proxy-production-login.ankama-games.com/authorized',
      origin_tracker: 'https://www.dofus-touch.com/',
    };
    for (const [key, fallback] of Object.entries(defaults)) {
      if (target.searchParams.has(key) && (!target.searchParams.get(key) || target.searchParams.get(key) === 'undefined')) {
        target.searchParams.set(key, fallback);
      }
    }
    res.writeHead(302, { Location: target.toString(), 'Cache-Control': 'no-store' });
    res.end();
    return;
  }

  const noStore = urlPath.startsWith('/build/') ||
    urlPath === '/manifest.json' ||
    urlPath === '/assetsVersions.json' ||
    urlPath === '/standalone.html' ||
    urlPath === '/';
  if (noStore) {
    res.setHeader('Cache-Control', 'no-store, no-cache, must-revalidate');
    res.setHeader('Pragma', 'no-cache');
    res.setHeader('Expires', '0');
  }

  if (urlPath === '/__oauth_callback' && req.method === 'GET') {
    const raw = parsedUrl.searchParams.get('url');
    if (raw) {
      pendingOAuthUrl = raw;
    } else if (parsedUrl.search) {
      pendingOAuthUrl = 'dofustouch://authorized' + parsedUrl.search;
    }
    res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
    res.end('<!doctype html><html><body><p>Login authorized. You can close this tab.</p><script>window.close();</script></body></html>');
    return;
  }

  if (urlPath === '/__oauth_poll' && req.method === 'GET') {
    const url = pendingOAuthUrl;
    pendingOAuthUrl = null;
    res.writeHead(200, { 'Content-Type': 'application/json' });
    res.end(JSON.stringify({ url: url || null }));
    return;
  }

  if (urlPath === '/__autoupdate/status' && req.method === 'GET') {
    try {
      const status = await checkForUpdate();
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ ok: true, ...status }));
    } catch (err) {
      res.writeHead(500, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ ok: false, error: err.message }));
    }
    return;
  }

  if (urlPath === '/__autoupdate' && req.method === 'POST') {
    try {
      if (!updateInFlight) {
        updateInFlight = applyUpdate().finally(() => {
          updateInFlight = null;
        });
      }
      const result = await updateInFlight;
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ ok: true, ...result }));
    } catch (err) {
      res.writeHead(500, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ ok: false, error: err.message }));
    }
    return;
  }

  // The capture rig injects its JS hook before the bundle runs. Constants are
  // substituted server-side from the environment set by capture/run.py.
  if (urlPath === '/__capture/inject.js') {
    const tplPath = path.join(ROOT, 'capture', 'inject.template.js');
    fs.readFile(tplPath, 'utf8', (err, text) => {
      if (err) {
        res.writeHead(404);
        res.end('Not found');
        return;
      }
      const session = {
        instance: parsedUrl.searchParams.get('instance') || process.env.DOFUS_INSTANCE || 'default',
        generation: parsedUrl.searchParams.get('generation') || process.env.DOFUS_GENERATION || 'manual',
        version: parsedUrl.searchParams.get('clientVersion') || process.env.DOFUS_CLIENT_VERSION || 'unknown',
        collector: process.env.DOFUS_CAPTURE_URL || `http://127.0.0.1:${process.env.DOFUS_CAPTURE_PORT || '8766'}`,
        pageFrom: parsedUrl.searchParams.get('pageFrom') || process.env.DOFUS_PAGE_FROM || '0'
      };
      let out;
      try {
        out = renderInject({
          instance: session.instance,
          generation: session.generation,
          clientVersion: session.version,
          collector: session.collector,
          pageFrom: Number(session.pageFrom) || 0,
        });
      } catch (e) {
        res.writeHead(500, { 'Content-Type': 'text/plain; charset=utf-8' });
        res.end('capture hook render failed: ' + e.message);
        return;
      }
      res.writeHead(200, { 'Content-Type': 'application/javascript; charset=utf-8' });
      res.end(out);
    });
    return;
  }

  const rel = urlPath === '/' ? 'standalone.html' : urlPath.replace(/^\/+/, '');
  const safePath = path.normalize(path.join(WWW_DIR, rel));
  if (!safePath.startsWith(WWW_DIR)) {
    res.writeHead(403);
    res.end('Forbidden');
    return;
  }

  fs.readFile(safePath, (err, data) => {
    if (err) {
      res.writeHead(404);
      res.end('Not found');
      return;
    }
    const ext = path.extname(safePath).toLowerCase();
    let body = data;
    const wantsCapture = ext === '.html' && parsedUrl.searchParams.get('capture') === '1' && parsedUrl.searchParams.get('hook') !== 'cdp';
    const wantsAgent = ext === '.html' && parsedUrl.searchParams.get('agent') === '1';
    if (wantsCapture || wantsAgent) {
      let captureScript = '';
      if (wantsCapture) {
        const injectParams = new URLSearchParams();
        for (const k of ['instance', 'generation', 'clientVersion', 'pageFrom']) {
          const v = parsedUrl.searchParams.get(k);
          if (v != null) injectParams.set(k, v);
        }
        const qs = injectParams.toString();
        const src = '/__capture/inject.js' + (qs ? '?' + qs : '');
        captureScript = `<script src="${src}"></script>`;
      }
      const agentScripts = wantsAgent
        ? '<script src="/__agent/contracts.generated.js"></script><script src="/__agent/mobile-disguise.js"></script>'
        : '';
      body = Buffer.from(String(data).replace(/<head>/i, `<head>${captureScript}${agentScripts}`));
    }
    res.writeHead(200, { 'Content-Type': MIME[ext] || 'application/octet-stream' });
    res.end(body);
  });
});

server.listen(PORT, '127.0.0.1', () => {
  console.log(`Serving ${WWW_DIR} on http://127.0.0.1:${PORT}/standalone.html`);
});
