// Capture the /authorize network exchange: status, headers, redirects, cookies.
const { CDP } = require('./harness.js');
const crypto = require('crypto');
const sleep = (ms) => new Promise(r => setTimeout(r, ms));

(async () => {
  const port = process.argv[2];
  const verifier = crypto.randomBytes(48).toString('base64url');
  const challenge = crypto.createHash('sha256').update(verifier).digest('base64url');

  const list = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
  const page = list.find(t => t.type === 'page');
  const cdp = new CDP(page.webSocketDebuggerUrl);
  await cdp.connect();
  await cdp.send('Network.enable');
  await cdp.send('Network.clearBrowserCookies');

  await cdp.send('Page.navigate', { url: 'https://auth.ankama.com/' });
  await sleep(1500);
  const r = await cdp.send('Runtime.evaluate', {
    expression: `(async()=>{const r=await fetch('/token/create-guest',{method:'POST',headers:{'content-type':'application/x-www-form-urlencoded'},body:'client_id=18'});return r.status+' '+await r.text();})()`,
    awaitPromise: true, returnByValue: true
  });
  const out = (r.result && r.result.result && r.result.result.value) || '';
  let token = '';
  try { token = JSON.parse(out.slice(out.indexOf(' ') + 1)).token; } catch (e) {}
  console.log('token:', token ? token.slice(0, 10) + '...' : 'NONE');

  cdp.events.length = 0;
  const loginUrl = 'https://auth.ankama.com/login/ankama-guest?' + new URLSearchParams({
    client_id: '18', code_challenge: challenge, redirect_uri: 'dofustouch://authorized',
    origin_tracker: 'https://www.dofus-touch.com/', token
  }).toString();
  await cdp.send('Page.navigate', { url: loginUrl });
  await sleep(10000);

  for (const ev of cdp.events) {
    if (!ev.method) continue;
    if (ev.method === 'Network.requestWillBeSent') {
      const q = ev.params.request;
      if (!/auth\.ankama\.com/.test(q.url)) continue;
      console.log('REQ', q.method, q.url.slice(0, 150));
      if (q.headers && q.headers.Referer) console.log('    referer', q.headers.Referer.slice(0, 120));
      if (q.headers && q.headers.Cookie) console.log('    cookie', q.headers.Cookie.slice(0, 80));
    } else if (ev.method === 'Network.responseReceived') {
      const q = ev.params.response;
      if (!/auth\.ankama\.com/.test(q.url)) continue;
      console.log('RES', q.status, q.url.slice(0, 150));
      const h = q.headers || {};
      for (const k of Object.keys(h)) if (/^(location|set-cookie|x-cache|x-amzn|content-type)/i.test(k)) console.log('    ', k + ':', String(h[k]).slice(0, 180));
    } else if (ev.method === 'Network.loadingFailed') {
      console.log('FAIL', ev.params.errorText, ev.params.blockedReason || '');
    }
  }
  const u = await cdp.send('Runtime.evaluate', { expression: 'location.href', returnByValue: true });
  console.log('FINAL', ((u.result && u.result.result && u.result.result.value) || '').slice(0, 200));
  await cdp.ws.close();
  process.exit(0);
})().catch(e => { console.error('FATAL', e.message); process.exit(1); });
