// Capture cookie lifecycle: create-guest Set-Cookie, full jar, and exact
// headers on the /authorize request (Sec-Fetch-*, Cookie, Referer).
const { CDP } = require('./harness.js');
const crypto = require('crypto');

const AUTH = 'https://auth.ankama.com';
const REFERER = 'https://www.dofus-touch.com/';
const DEEPLINK = 'dofustouch://authorized';
const sleep = (ms) => new Promise(r => setTimeout(r, ms));
const un = (r) => r.result || r;

async function jar(cdp) {
  const c = un(await cdp.send('Network.getAllCookies')).cookies || [];
  return c.filter(x => /ankama|dofus/i.test(x.domain));
}
function showJar(list, label) {
  console.log(`\n--- cookies ${label} (${list.length}) ---`);
  for (const c of list) console.log(`  ${c.domain}  ${c.name}=${String(c.value).slice(0,32)}  (httpOnly=${c.httpOnly} sameSite=${c.sameSite} secure=${c.secure})`);
}

async function main() {
  const cdp = new CDP(process.argv[2]);
  await cdp.connect();
  await cdp.enableDomains();

  await cdp.send('Page.navigate', { url: AUTH + '/login/ankama-guest?client_id=18' });
  await sleep(3000);
  showJar(await jar(cdp), 'after landing');

  cdp.clearEvents();
  const r = await cdp.eval(`(async()=>{const r=await fetch('/token/create-guest',{method:'POST',headers:{'content-type':'application/x-www-form-urlencoded'},body:'client_id=18',credentials:'include'});return {s:r.status,t:await r.text()};})()`, true, true);
  await sleep(500);
  const token = JSON.parse(r.t).token;
  console.log('\ncreate-guest status:', r.s, 'token:', token.slice(0, 20) + '...');

  const cgResp = cdp.getEvents('Network.responseReceived').map(e => e.params).filter(x => /create-guest/.test(x.response.url));
  for (const x of cgResp) {
    console.log('\ncreate-guest response headers:');
    for (const [k, v] of Object.entries(x.response.headers || {})) console.log(`  ${k}: ${String(v).slice(0, 140)}`);
  }
  const cgExtra = cdp.getEvents('Network.responseReceivedExtraInfo').map(e => e.params).filter(x => /create-guest/.test(x.requestId || '') || true);
  for (const x of cgExtra) {
    if (x.headersText && /set-cookie/i.test(x.headersText)) {
      console.log('  raw extra head:', x.headersText.split('\r\n').filter(l => /set-cookie/i.test(l)).join(' | ').slice(0, 300));
    }
  }
  showJar(await jar(cdp), 'after create-guest');

  // Now full flow and capture authorize request headers.
  const verifier = crypto.randomBytes(48).toString('base64url');
  const challenge = crypto.createHash('sha256').update(verifier).digest('base64');
  const p = new URLSearchParams({ client_id: '18', code_challenge: challenge, redirect_uri: DEEPLINK, origin_tracker: REFERER, token });
  const url = `${AUTH}/login/ankama-guest?${p.toString()}`;

  cdp.clearEvents();
  await cdp.send('Page.navigate', { url });
  await sleep(7000);

  const authReq = cdp.getEvents('Network.requestWillBeSent').map(e => e.params).find(x => x.request.url.includes('/authorize'));
  if (authReq) {
    console.log('\n=== /authorize REQUEST HEADERS ===');
    for (const [k, v] of Object.entries(authReq.request.headers || {})) console.log(`  ${k}: ${String(v).slice(0, 220)}`);
  }
  showJar(await jar(cdp), 'after authorize');

  await cdp.ws.close();
  process.exit(0);
}
main().catch(e => { console.error('Fatal:', e.message); process.exit(1); });
