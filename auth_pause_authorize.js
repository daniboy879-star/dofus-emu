// Prove the race: pause the auto-navigation to /authorize, let challenge.js
// finish upgrading aws-waf-token, then resume. Compare cookie before/after.
const { CDP } = require('./harness.js');
const crypto = require('crypto');

const AUTH = 'https://auth.ankama.com';
const REFERER = 'https://www.dofus-touch.com/';
const DEEPLINK = 'dofustouch://authorized';
const sleep = (ms) => new Promise(r => setTimeout(r, ms));

async function wafCookie(cdp) {
  const resp = await cdp.send('Network.getAllCookies');
  const ck = resp.result || resp;
  const c = (ck.cookies || []).find(x => x.name === 'aws-waf-token' && /ankama/.test(x.domain));
  return c ? c.value : null;
}

async function main() {
  const cdp = new CDP(process.argv[2]);
  await cdp.connect();
  await cdp.enableDomains();

  // Intercept only the authorize navigation.
  await cdp.send('Fetch.enable', { patterns: [{ urlPattern: '*login/ankama-guest/authorize*', requestStage: 'Request' }] });

  await cdp.send('Page.navigate', { url: AUTH + '/login/ankama-guest?client_id=18' });
  await sleep(3000);
  const r = await cdp.eval(`(async()=>{const r=await fetch('/token/create-guest',{method:'POST',headers:{'content-type':'application/x-www-form-urlencoded'},body:'client_id=18',credentials:'include'});return {s:r.status,t:await r.text()};})()`, true, true);
  const token = JSON.parse(r.t).token;
  const verifier = crypto.randomBytes(48).toString('base64url');
  const challenge = crypto.createHash('sha256').update(verifier).digest('base64');
  const p = new URLSearchParams({ client_id: '18', code_challenge: challenge, redirect_uri: DEEPLINK, origin_tracker: REFERER, token });
  const url = `${AUTH}/login/ankama-guest?${p.toString()}`;

  const beforeLogin = await wafCookie(cdp);
  console.log('waf token before login nav:', beforeLogin ? beforeLogin.slice(-20) : 'none');

  cdp.clearEvents();
  await cdp.send('Page.navigate', { url });

  // Wait for the authorize request to pause.
  let paused = null;
  for (let i = 0; i < 60 && !paused; i++) {
    await sleep(250);
    const evs = cdp.getEvents('Fetch.requestPaused');
    if (evs.length) paused = evs[0].params;
  }
  if (!paused) { console.log('authorize request never paused'); process.exit(1); }

  console.log('\nPAUSED authorize:', paused.request.url.slice(0, 100));
  const reqCookie = paused.request.headers.Cookie || paused.request.headers.cookie || '(none)';
  console.log('request cookie has aws-waf-token:', /aws-waf-token=/.test(reqCookie));

  const c0 = await wafCookie(cdp);
  console.log('cookie at pause:', c0 ? c0.slice(-24) : 'none');

  // Let challenge.js run while the navigation is held.
  for (const s of [3, 3, 3, 3]) {
    await sleep(s * 1000);
    const c = await wafCookie(cdp);
    console.log(`  +${s}s cookie:`, c ? c.slice(-24) : 'none', c === c0 ? '(unchanged)' : '(CHANGED)');
  }

  const c1 = await wafCookie(cdp);
  console.log('\nresuming authorize; cookie changed during wait:', c0 !== c1);
  await cdp.send('Fetch.continueRequest', { requestId: paused.requestId }, 20000);
  await cdp.send('Fetch.disable');

  await sleep(6000);
  const finalUrl = await cdp.eval('location.href', true, false);
  const body = await cdp.eval('(document.body&&document.body.innerText||"").slice(0,200)', true, false);
  const resps = cdp.getEvents('Network.responseReceived').map(e => e.params).filter(x => x.type === 'Document' && /ankama-guest|login-authorized/.test(x.response.url));
  console.log('\n=== RESULT ===');
  for (const rp of resps) {
    const h = rp.response.headers || {};
    console.log(`  ${rp.response.status} ${rp.response.url.slice(0, 100)}  x-cache=${h['x-cache'] || ''}${h.location ? '  loc=' + h.location.slice(0, 80) : ''}`);
  }
  console.log('final:', finalUrl.slice(0, 200));
  console.log('body :', JSON.stringify(body));
  if (/[?&]code=/.test(finalUrl)) console.log('*** CODE IN FINAL URL ***');

  await cdp.ws.close();
  process.exit(0);
}
main().catch(e => { console.error('Fatal:', e.message); process.exit(1); });
