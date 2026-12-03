// Deep probe of /authorize: request+response headers, body, retries, cookies.
const { CDP } = require('./harness.js');
const sleep = (ms) => new Promise(r => setTimeout(r, ms));

(async () => {
  const port = process.argv[2];
  const list = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
  const page = list.find(t => t.type === 'page');
  const cdp = new CDP(page.webSocketDebuggerUrl);
  await cdp.connect();
  await cdp.send('Network.enable');
  await cdp.send('Page.enable');

  await cdp.send('Page.navigate', { url: 'https://auth.ankama.com/' });
  await sleep(2000);

  const r = await cdp.send('Runtime.evaluate', {
    expression: `(async()=>{const r=await fetch('/token/create-guest',{method:'POST',headers:{'content-type':'application/x-www-form-urlencoded'},body:'client_id=18'});const t=await r.text();return r.status+' '+t;})()`,
    awaitPromise: true, returnByValue: true
  });
  const out = (r.result && r.result.result && r.result.result.value) || '';
  const token = JSON.parse(out.slice(out.indexOf(' ') + 1)).token;
  console.log('token', token.slice(0, 8) + '...');

  const loginUrl = 'https://auth.ankama.com/login/ankama-guest?' + new URLSearchParams({
    client_id: '18', code_challenge: 'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA', redirect_uri: 'dofustouch://authorized',
    origin_tracker: 'https://www.dofus-touch.com/', token
  }).toString();

  cdp.events.length = 0;
  await cdp.send('Page.navigate', { url: loginUrl });
  await sleep(9000);

  const dumpAuth = () => {
    for (const ev of cdp.events) {
      if (ev.method === 'Network.requestWillBeSent' && /ankama-guest\/authorize/.test(ev.params.request.url)) {
        console.log('REQ', ev.params.request.method, ev.params.request.url.slice(0, 120));
        const h = ev.params.request.headers || {};
        for (const k of Object.keys(h)) console.log('   >', k + ':', String(h[k]).slice(0, 160));
      }
      if (ev.method === 'Network.responseReceived' && /ankama-guest\/authorize/.test(ev.params.response.url)) {
        console.log('RES', ev.params.response.status, ev.params.response.statusText || '', ev.params.response.mimeType);
        const h = ev.params.response.headers || {};
        for (const k of Object.keys(h)) console.log('   <', k + ':', String(h[k]).slice(0, 200));
      }
    }
  };
  dumpAuth();

  const state = await cdp.send('Runtime.evaluate', { expression: 'location.href', returnByValue: true });
  const url = (state.result && state.result.result && state.result.result.value) || '';
  console.log('FINAL URL', url.slice(0, 260));

  // body of the error page
  const b = await cdp.send('Runtime.evaluate', {
    expression: `({title:document.title, text:((document.body&&document.body.innerText)||''), html:(document.documentElement?document.documentElement.outerHTML:'').slice(0,4000)})`,
    returnByValue: true
  });
  const body = (b.result && b.result.result && b.result.result.value) || {};
  console.log('BODY TEXT:', JSON.stringify(body.text || '').slice(0, 400));
  // look for any inline error code / request id
  const m = (body.html || '').match(/request_id[^<]{0,80}/i);
  console.log('REQID:', m ? m[0] : 'none');

  // cookies
  const ck = await cdp.send('Network.getAllCookies', {});
  const cookies = ((ck.result || ck).cookies) || [];
  console.log('COOKIES', cookies.length);
  for (const c of cookies) console.log('  ', c.name, '@', c.domain, c.path, 'len', (c.value || '').length);

  // Retry the authorize URL a few times (WAF 403 -> re-request pattern)
  const authUrl = url;
  for (let i = 1; i <= 3 && /ankama-guest\/authorize/.test(authUrl); i++) {
    cdp.events.length = 0;
    await cdp.send('Page.navigate', { url: authUrl });
    await sleep(3500);
    let st = '';
    for (const ev of cdp.events) {
      if (ev.method === 'Network.responseReceived' && /ankama-guest\/authorize/.test(ev.params.response.url)) {
        st = ev.params.response.status + ' waf=' + JSON.stringify((ev.params.response.headers || {})['x-amzn-waf-action']);
      }
    }
    const s2 = await cdp.send('Runtime.evaluate', { expression: "({u:location.href,t:((document.body&&document.body.innerText)||'').replace(/\\s+/g,' ').slice(0,120)})", returnByValue: true });
    console.log('RETRY', i, st, JSON.stringify((s2.result && s2.result.result && s2.result.result.value) || {}));
  }

  await cdp.ws.close();
  process.exit(0);
})().catch(e => { console.error('FATAL', e.message); process.exit(1); });
