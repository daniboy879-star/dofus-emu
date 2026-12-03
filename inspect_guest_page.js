// Inspect the 200 /login/ankama-guest page and the 403 /authorize response:
// full headers, request headers, and response bodies (the missing debug data).
const { CDP } = require('./harness.js');
const crypto = require('crypto');
const fs = require('fs');

const AUTH = 'https://auth.ankama.com';
const REFERER = 'https://www.dofus-touch.com/';
const DEEPLINK = 'dofustouch://authorized';
const sleep = (ms) => new Promise(r => setTimeout(r, ms));

async function main() {
  const cdpUrl = process.argv[2];
  const cdp = new CDP(cdpUrl);
  await cdp.connect();
  await cdp.enableDomains();

  await cdp.send('Page.navigate', { url: AUTH + '/login/ankama-guest?client_id=18' });
  await sleep(3000);

  // create token in-page
  const r = await cdp.eval(`(async()=>{const r=await fetch('/token/create-guest',{method:'POST',headers:{'content-type':'application/x-www-form-urlencoded'},body:'client_id=18',credentials:'include'});return {s:r.status,t:await r.text()};})()`, true, true);
  const token = JSON.parse(r.t).token;
  const verifier = crypto.randomBytes(48).toString('base64url');
  const challenge = crypto.createHash('sha256').update(verifier).digest('base64');

  const p = new URLSearchParams({ client_id: '18', code_challenge: challenge, redirect_uri: DEEPLINK, origin_tracker: REFERER, token });
  const url = `${AUTH}/login/ankama-guest?${p.toString()}`;

  cdp.clearEvents();
  await cdp.send('Network.enable');
  await cdp.send('Page.navigate', { url });
  await sleep(6000);

  const sent = cdp.getEvents('Network.requestWillBeSent').map(e => e.params);
  const resp = cdp.getEvents('Network.responseReceived').map(e => e.params);

  console.log('=== DOCUMENT REQUESTS / RESPONSES ===');
  for (const rq of sent) {
    if (!/ankama-guest/.test(rq.request.url)) continue;
    console.log('\n>>> REQUEST', rq.request.method, rq.request.url.slice(0, 160));
    const h = rq.request.headers || {};
    for (const k of Object.keys(h)) if (/^(user-agent|origin|referer|x-requested|cookie|accept|sec-)/i.test(k)) console.log(`    ${k}: ${h[k]}`.slice(0, 220));
  }
  for (const rp of resp) {
    if (rp.type !== 'Document' || !/ankama-guest/.test(rp.response.url)) continue;
    console.log(`\n<<< RESPONSE ${rp.response.status} ${rp.response.url.slice(0, 140)}`);
    const h = rp.response.headers || {};
    for (const k of Object.keys(h)) console.log(`    ${k}: ${String(h[k]).slice(0, 200)}`);
  }

  // Grab bodies for the two document responses.
  console.log('\n=== BODIES ===');
  for (const rp of resp) {
    if (rp.type !== 'Document' || !/ankama-guest/.test(rp.response.url)) continue;
    try {
      const b = await cdp.send('Network.getResponseBody', { requestId: rp.requestId });
      const body = b.base64Encoded ? Buffer.from(b.body, 'base64').toString('utf8') : b.body;
      const fn = rp.response.status + '_' + (rp.response.url.includes('/authorize') ? 'authorize' : 'login') + '.html';
      fs.writeFileSync('/tmp/' + fn, body);
      console.log(`\n--- ${fn} (${body.length} bytes) ---`);
      console.log(body.slice(0, 1200));
    } catch (e) { console.log('  body err', rp.response.status, e.message); }
  }

  // Cookies present now
  const ck = await cdp.send('Network.getAllCookies');
  console.log('\n=== COOKIES (' + ck.cookies.length + ') ===');
  for (const c of ck.cookies) if (/ankama/.test(c.domain)) console.log(`  ${c.domain} ${c.name}=${String(c.value).slice(0,24)} (httpOnly=${c.httpOnly})`);

  await cdp.ws.close();
  process.exit(0);
}
main().catch(e => { console.error('Fatal:', e.message); process.exit(1); });
