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

function json(res, status, body) {
  res.writeHead(status, { 'Content-Type': 'application/json' });
  res.end(JSON.stringify(body));
}

const routes = {
  'GET /__oauth_callback': ({ res, parsedUrl }) => {
    const raw = parsedUrl.searchParams.get('url');
    if (raw) {
      pendingOAuthUrl = raw;
    } else if (parsedUrl.search) {
      pendingOAuthUrl = process.env.DOFUS_REDIRECT_URI || 'dofustouch://authorized' + parsedUrl.search;
    }
    res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
    res.end('<!doctype html><html><body><p>Login authorized. You can close this tab.</p><script>window.close();</script></body></html>');
  },
  'GET /__oauth_poll': ({ res }) => {
    const url = pendingOAuthUrl;
    pendingOAuthUrl = null;
    json(res, 200, { url: url || null });
  },
  'GET /__autoupdate/status': async ({ res }) => {
    try {
      const status = await checkForUpdate();
      json(res, 200, { ok: true, ...status });
    } catch (err) {
      json(res, 500, { ok: false, error: err.message });
    }
  },
  'POST /__autoupdate': async ({ res }) => {
    try {
      if (!updateInFlight) {
        updateInFlight = applyUpdate().finally(() => {
          updateInFlight = null;
        });
      }
      const result = await updateInFlight;
      json(res, 200, { ok: true, ...result });
    } catch (err) {
      json(res, 500, { ok: false, error: err.message });
    }
  },
};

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

  const route = routes[req.method + ' ' + urlPath];
  if (route) {
    await route({ req, res, parsedUrl, urlPath });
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
          + 'if(!window.chrome.webview)window.chrome.webview={};'
          + 'if(!window.chrome.webview._listeners)window.chrome.webview._listeners=[];'
          + 'if(typeof window.chrome.webview.postMessage!=="function"){window.chrome.webview.postMessage=function(msg){'
          + 'try{var s=typeof msg==="string"?msg:JSON.stringify(msg);'
          + 'if(window.external&&window.external.sendMessage){window.external.sendMessage(s);}'
          + 'else if(typeof window.__linuxHostPostMessage==="function"){window.__linuxHostPostMessage(s);}'
          + '}catch(e){}};}'
          + 'if(typeof window.chrome.webview.addEventListener!=="function"){window.chrome.webview.addEventListener=function(type,fn){'
          + 'if(type==="message"&&typeof fn==="function")window.chrome.webview._listeners.push(fn);};}'
          + 'if(typeof window.chrome.webview.removeEventListener!=="function"){window.chrome.webview.removeEventListener=function(type,fn){'
          + 'var a=window.chrome.webview._listeners,i=a.indexOf(fn);if(i>=0)a.splice(i,1);};}'
          + 'window.__hostEvalBridge=window.__hostEvalBridge||{};'
          + 'window.__hostEvalBridge._seen=window.__hostEvalBridge._seen||{};'
          + 'function __recv(m){try{var d=typeof m==="string"?JSON.parse(m):m;'
          + 'if(d&&d.__hostEval){if(window.__hostEvalBridge._seen[d.__hostEval])return;window.__hostEvalBridge._seen[d.__hostEval]=1;delete window.__hostEvalBridge._seen[d.__hostEval-256];'
          + 'var r;try{r=eval(d.script);}catch(e){r={__err:String(e)}};'
          + 'var p;try{p=JSON.stringify(r);}catch(e){try{p=JSON.stringify(String(r));}catch(e2){p="null";}}'
          + 'if(p===undefined)p="null";'
          + 'var out=JSON.stringify({__hostEvalResult:d.__hostEval,result:p});'
          + 'if(window.chrome&&window.chrome.webview)window.chrome.webview.postMessage(out);'
          + 'return;}}catch(e){}'
          + 'if(window.chrome&&window.chrome.webview&&window.chrome.webview._listeners){'
          + 'for(var hi=0;hi<window.chrome.webview._listeners.length;hi++){'
          + 'try{window.chrome.webview._listeners[hi]({data:d,type:"message"});}catch(eH){}}}'
          + 'if(window.__onHostMessage)try{window.__onHostMessage(m);}catch(e){}}'
          + 'function _attachRecv(){try{'
          + 'if(window.__hostEvalBridge._attached)return;'
          + 'if(window.external&&typeof window.external.receiveMessage==="function"){'
          + 'window.__hostEvalBridge._attached=true;'
          + 'try{window.external.receiveMessage(function(m){__recv(m);});}catch(e){window.__hostEvalBridge._attached=false;}'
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
        inject += '<script>(function(){'
          + 'var TRIES_KEY="dfAutoLoginTries",LAST_KEY="dfAutoLoginLast";'
          + 'function getGuest(){try{var r=localStorage.getItem("dofus.1");var p=r?JSON.parse(r):null;var g=p&&p["all#guestAccount"];return (g&&g.login&&g.password)?g:null;}catch(e){return null;}}'
          + 'function inWorld(){try{var pd=window.gui&&window.gui.playerData;var id=(pd&&pd.characterBaseInformations&&pd.characterBaseInformations.id)||(pd&&pd.id);return id!=null&&id!==0;}catch(e){return false;}}'
          + 'function loginVisible(){try{var ls=window.gui&&window.gui.loginScreen;var sp=window.gui&&window.gui.splashScreen;return !!(ls&&ls.isVisible&&ls.isVisible()&&(!sp||!sp.isVisible||!sp.isVisible()));}catch(e){return false;}}'
          + 'function closeFailPopups(){try{var els=document.querySelectorAll(".ConfirmPopup .Button,.ConfirmPopup button,.PopupAbstract .Button");for(var i=0;i<els.length;i++){var t=(els[i].innerText||"").trim().toLowerCase();if(t==="ok"||t==="close"||t==="no"||t==="cancel"){var pop=els[i].closest(".ConfirmPopup,.PopupAbstract,.simplePopup");if(pop){var txt=(pop.innerText||"").toLowerCase();if(txt.indexOf("connection failed")>=0||txt.indexOf("unable to log in")>=0||txt.indexOf("new version")>=0){els[i].click();return true;}}}}}catch(e){}return false;}'
          + 'function doLogin(){var g=getGuest();if(!g)return "no-guest";var ls=window.gui&&window.gui.loginScreen;if(!ls)return "no-ls";if(typeof ls._login==="function"){try{ls._login({account:g.login,password:g.password});return "login";}catch(e){}}if(typeof ls.playWithGuest==="function"){try{ls.playWithGuest();return "play";}catch(e){}}return "no-method";}'
          + 'var tries=0;try{tries=parseInt(sessionStorage.getItem(TRIES_KEY)||"0",10)||0;}catch(e){}'
          + 'var timer=setInterval(function(){'
          + '  try{'
          + '    if(inWorld()){clearInterval(timer);return;}'
          + '    closeFailPopups();'
          + '    if(!loginVisible())return;'
          + '    var g=getGuest(); if(!g)return;'
          + '    var now=Date.now(); var last=0; try{last=parseFloat(sessionStorage.getItem(LAST_KEY)||"0")||0;}catch(e){}'
          + '    if(now-last<20000)return;'
          + '    if(tries>=8){clearInterval(timer);console.log("[AutoLogin] gave up after 8 tries");return;}'
          + '    tries++; try{sessionStorage.setItem(TRIES_KEY,String(tries));sessionStorage.setItem(LAST_KEY,String(now));}catch(e){}'
          + '    console.log("[AutoLogin] attempt "+tries+"/8 for "+g.login);'
          + '    doLogin();'
          + '  }catch(e){}'
          + '},3000);'
          + 'console.log("[AutoLogin] watcher installed");'
          + '})();</script>';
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
