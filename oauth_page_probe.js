// Dump WAF cookie + inspect the login page HTML and the authorize fetch result in-page.
const { CDP } = require('./harness.js');
const fs = require('fs');
const sleep = (ms) => new Promise(r => setTimeout(r, ms));

(async () => {
  const port = process.argv[2];
  const list = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
  const page = list.find(t => t.type === 'page');
  const cdp = new CDP(page.webSocketDebuggerUrl);
  await cdp.connect();
  await cdp.send('Network.enable');

  await cdp.send('Page.navigate', { url: 'https://auth.ankama.com/' });
  await sleep(1500);

  // fresh token in-page
  const r0 = await cdp.send('Runtime.evaluate', {
    expression: `(async()=>{const r=await fetch('/token/create-guest',{method:'POST',headers:{'content-type':'application/x-www-form-urlencoded'},body:'client_id=18'});const t=await r.text();return t;})()`,
    awaitPromise: true, returnByValue: true
  });
  const token = JSON.parse((r0.result && r0.result.result && r0.result.result.value) || '{}').token;
  console.log('token', token ? token.slice(0, 8) + '...' : 'NONE');

  const ck = await cdp.send('Network.getAllCookies', {});
  const cookies = ((ck.result || ck).cookies) || [];
  const waf = cookies.find(c => c.name === 'aws-waf-token');
  if (waf) {
    fs.writeFileSync('/tmp/waf_cookie.txt', waf.value);
    console.log('waf cookie len', waf.value.length, 'domain', waf.domain, 'sameSite', waf.sameSite, 'httpOnly', waf.httpOnly, 'expires', waf.expires);
  } else console.log('NO WAF COOKIE');

  const loginUrl = 'https://auth.ankama.com/login/ankama-guest?' + new URLSearchParams({
    client_id: '18', code_challenge: 'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA', redirect_uri: 'dofustouch://authorized',
    origin_tracker: 'https://www.dofus-touch.com/', token
  }).toString();

  // fetch the login page HTML in-page (carries cookies)
  const r1 = await cdp.send('Runtime.evaluate', {
    expression: `(async()=>{const r=await fetch(${JSON.stringify(loginUrl)},{credentials:'include'});const t=await r.text();return JSON.stringify({status:r.status,text:t});})()`,
    awaitPromise: true, returnByValue: true
  });
  let pageHtml = '';
  try { pageHtml = JSON.parse((r1.result && r1.result.result && r1.result.result.value) || '{}').text || ''; } catch (e) {}
  fs.writeFileSync('/tmp/login_guest_page.html', pageHtml);
  console.log('login page len', pageHtml.length);
  const btn = pageHtml.match(/<a[^>]*class="[^"]*btn[^"]*"[^>]*>/i);
  console.log('BTN', btn ? btn[0].slice(0, 400) : 'none');
  const hrefs = [...pageHtml.matchAll(/href="([^"]+)"/g)].map(m => m[1]).slice(0, 8);
  console.log('HREFS', JSON.stringify(hrefs).slice(0, 500));
  const forms = pageHtml.match(/<form[\s\S]{0,300}/i);
  console.log('FORM', forms ? forms[0].slice(0, 300) : 'none');
  // inline data / state
  const states = [...pageHtml.matchAll(/state[^,;<]{0,120}/gi)].map(m => m[0]).slice(0, 6);
  console.log('STATE-ISH', JSON.stringify(states).slice(0, 500));

  // in-page fetch the authorize URL with manual redirect
  const authUrl = new URL('/login/ankama-guest/authorize', 'https://auth.ankama.com/');
  authUrl.searchParams.set('client_id', '18');
  authUrl.searchParams.set('token', token);
  authUrl.searchParams.set('origin_tracker', 'https://www.dofus-touch.com/');
  // construct state like the SPA
  const stateObj = { state_id: 'deadbeefdeadbeefdeadbeefdeadbeefdeadbeefdeadbeefdeadbeefdeadbeef', redirect_uri: 'dofustouch://authorized', provider: 'AnkamaGuest' };
  const state = Buffer.from(JSON.stringify(stateObj)).toString('base64');
  authUrl.searchParams.set('redirect_uri', 'https://auth.ankama.com/login-authorized?state=' + state);

  const r2 = await cdp.send('Runtime.evaluate', {
    expression: `(async()=>{const r=await fetch(${JSON.stringify(authUrl.toString())},{credentials:'include',redirect:'manual'});const t=await r.text();return JSON.stringify({status:r.status,type:r.type,loc:r.headers.get('location'),text:t.slice(0,300)});})()`,
    awaitPromise: true, returnByValue: true
  });
  console.log('AUTHZ FETCH', (r2.result && r2.result.result && r2.result.result.value) || '');

  await cdp.ws.close();
  process.exit(0);
})().catch(e => { console.error('FATAL', e.message); process.exit(1); });
