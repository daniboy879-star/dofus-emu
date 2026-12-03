#!/usr/bin/env node
'use strict';

const http = require('http');
const fs = require('fs');
const path = require('path');
const { checkForUpdate, applyUpdate } = require('./autoupdate-linux');

const ROOT = path.resolve(__dirname, '..');
const WWW_DIR = path.join(ROOT, 'client', 'www');
const PORT = parseInt(process.env.DOFUS_WEB_PORT || '8765', 10);

function relayPortForPage(parsedUrl) {
  // An explicit host value owns this page, including an invalid/disabled one:
  // never silently send a per-instance page to another instance's default relay.
  const raw = parsedUrl.searchParams.has('relayPort')
    ? parsedUrl.searchParams.get('relayPort') : process.env.DOFUS_PROXY_PORT;
  if (!/^\d+$/.test(String(raw || ''))) return null;
  const port = Number(raw);
  return Number.isInteger(port) && port > 0 && port <= 65535 ? port : null;
}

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
  const noStore = urlPath.startsWith('/build/') ||
    urlPath.startsWith('/js/') ||
    urlPath.startsWith('/__agent/') ||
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
      pendingOAuthUrl = process.env.DOFUS_REDIRECT_URI || 'dofustouch://authorized' + parsedUrl.search;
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

  // The desktop host normally injects these at document start. Linux capture
  // serves the same agent bus only when autopilot explicitly requests it.
  const agentAssets = {
    '/__agent/contracts.generated.js': path.join(ROOT, 'scripts', 'contracts.generated.js'),
    '/__agent/mobile-disguise.js': path.join(ROOT, 'scripts', 'mobile-disguise.js'),
  };
  if (agentAssets[urlPath]) {
    fs.readFile(agentAssets[urlPath], (err, data) => {
      if (err) {
        res.writeHead(404);
        res.end('Not found');
        return;
      }
      res.writeHead(200, { 'Content-Type': 'application/javascript; charset=utf-8' });
      res.end(data);
    });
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
      const out = text
        .replace("'__INSTANCE__'", JSON.stringify(session.instance))
        .replace("'__GENERATION__'", JSON.stringify(session.generation))
        .replace("'__CLIENT_VERSION__'", JSON.stringify(session.version))
        .replace("'__COLLECTOR__'", JSON.stringify(session.collector))
        .replace('__PAGE_FROM__', session.pageFrom);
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
    if (ext === '.html') {
      const wantsCapture = parsedUrl.searchParams.get('capture') === '1';
      const wantsAgent = parsedUrl.searchParams.get('agent') === '1';
      const wantsHostShim = wantsAgent || parsedUrl.searchParams.get('hostshim') === '1';
      const relayPort = relayPortForPage(parsedUrl);
      // This bootstrap precedes both the agent and the page's CDN shim. The
      // Photino message bridge supports eval/OAuth, but has no update handler.
      let inject = '<script>window.__DOFUS_HOST_CAPABILITIES={clientUpdate:false};'
        + 'window.__DOFUS_INPUT_MODE="native";'
        + 'window.__DOFUS_CDN_RELAY=' + JSON.stringify({ enabled: !!relayPort, port: relayPort })
        + ';</script><script src="/js/linux-input.js"></script>';
      if (wantsHostShim) {
        inject += '<script>(function(){'
          + 'if(!window.chrome)window.chrome={};'
          + 'if(!window.chrome.webview){window.chrome.webview={postMessage:function(msg){'
          + 'try{var s=typeof msg==="string"?msg:JSON.stringify(msg);'
          + 'if(window.external&&window.external.sendMessage){window.external.sendMessage(s);}'
          + 'else if(typeof window.__linuxHostPostMessage==="function"){window.__linuxHostPostMessage(s);}'
          + '}catch(e){}}};}'
          + 'window.__hostEvalBridge=window.__hostEvalBridge||{};'
          + 'function __recv(m){try{var d=typeof m==="string"?JSON.parse(m):m;'
          + 'if(d&&d.__hostEval){var r;try{r=eval(d.script);}catch(e){r={__err:String(e)}};'
          + 'var p;try{p=JSON.stringify(r);}catch(e){try{p=JSON.stringify(String(r));}catch(e2){p="null";}}'
          + 'if(p===undefined)p="null";'
          + 'var out=JSON.stringify({__hostEvalResult:d.__hostEval,result:p});'
          + 'if(window.chrome&&window.chrome.webview)window.chrome.webview.postMessage(out);'
          + 'return;}}catch(e){} if(window.__onHostMessage)try{window.__onHostMessage(m);}catch(e){}}'
          + 'function _attachRecv(){try{'
          + 'if(window.external&&typeof window.external.receiveMessage==="function"){'
          + 'try{window.external.receiveMessage(function(m){__recv(m);});}catch(e){}'
          + '}' 
          + '}catch(e){}}'
          + '_attachRecv();setTimeout(_attachRecv,50);setTimeout(_attachRecv,200);'
          + 'window.addEventListener("message",function(e){if(e&&e.data)__recv(e.data);});'
          + '})();</script>';
      }
      if (wantsCapture) {
        const injectParams = new URLSearchParams();
        for (const k of ['instance', 'generation', 'clientVersion', 'pageFrom']) {
          const v = parsedUrl.searchParams.get(k);
          if (v != null) injectParams.set(k, v);
        }
        const qs = injectParams.toString();
        const src = '/__capture/inject.js' + (qs ? '?' + qs : '');
        inject += `<script src="${src}"></script>`;
      }
      if (wantsAgent) {
        inject += '<script src="/__agent/contracts.generated.js"></script><script src="/__agent/mobile-disguise.js"></script>';
      }
      if (inject) {
        body = Buffer.from(String(data).replace(/<head>/i, `<head>${inject}`));
      }
    }
    res.writeHead(200, { 'Content-Type': MIME[ext] || 'application/octet-stream' });
    res.end(body);
  });
});

server.listen(PORT, '127.0.0.1', () => {
  console.log(`Serving ${WWW_DIR} on http://127.0.0.1:${server.address().port}/standalone.html`);
});
