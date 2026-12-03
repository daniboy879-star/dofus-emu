// Test whether the guest-authorize app error is UA/client-hint gated by
// presenting an Android WebView identity (what the real Dofus Touch client uses).
const { CDP } = require('./harness.js');
const crypto = require('crypto');

const AUTH = 'https://auth.ankama.com';
const REFERER = 'https://www.dofus-touch.com/';
const DEEPLINK = 'dofustouch://authorized';
const sleep = (ms) => new Promise(r => setTimeout(r, ms));

const ANDROID_UA = 'Mozilla/5.0 (Linux; Android 10; SM-A515F Build/QP1A.190711.020; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/112.0.5615.137 Mobile Safari/537.36';
const META = {
  brands: [{ brand: 'Chromium', version: '112' }, { brand: 'Google Chrome', version: '112' }],
  fullVersion: '112.0.5615.137',
  platform: 'Android',
  platformVersion: '10',
  architecture: '',
  model: 'SM-A515F',
  mobile: true,
};

async function run(cdp, label) {
  await cdp.send('Page.navigate', { url: AUTH + '/login/ankama-guest?client_id=18' });
  await sleep(3000);
  const r = await cdp.eval(`(async()=>{const r=await fetch('/token/create-guest',{method:'POST',headers:{'content-type':'application/x-www-form-urlencoded'},body:'client_id=18',credentials:'include'});return {s:r.status,t:await r.text()};})()`, true, true);
  const token = JSON.parse(r.t).token;
  const verifier = crypto.randomBytes(48).toString('base64url');
  const challenge = crypto.createHash('sha256').update(verifier).digest('base64');
  const p = new URLSearchParams({ client_id: '18', code_challenge: challenge, redirect_uri: DEEPLINK, origin_tracker: REFERER, token });
  const url = `${AUTH}/login/ankama-guest?${p.toString()}`;

  cdp.clearEvents();
  await cdp.send('Page.navigate', { url });
  await sleep(8000);

  const resps = cdp.getEvents('Network.responseReceived').map(e => e.params).filter(x => x.type === 'Document' && /ankama-guest/.test(x.response.url));
  const reqs = cdp.getEvents('Network.requestWillBeSent').map(e => e.params).filter(x => /ankama-guest/.test(x.request.url));
  const finalUrl = await cdp.eval('location.href', true, false);
  const body = await cdp.eval('(document.body&&document.body.innerText||"").slice(0,140)', true, false);
  const ua = await cdp.eval('navigator.userAgent', true, false);

  console.log(`\n===== ${label} =====`);
  console.log('navigator.userAgent:', ua);
  for (const r of resps) {
    const h = r.response.headers || {};
    console.log(`  ${r.response.status} ${r.response.url.slice(0, 80)}  x-cache=${h['x-cache'] || ''}`);
  }
  const authReq = reqs.find(x => x.request.url.includes('/authorize'));
  if (authReq) console.log('  AUTHORIZE URL:', authReq.request.url);
  const codeReq = reqs.find(x => /[?&]code=/.test(x.request.url));
  if (codeReq) console.log('  *** CODE:', codeReq.request.url.slice(0, 200));
  console.log('  final:', finalUrl.slice(0, 160));
  console.log('  body :', JSON.stringify(body));
  return { finalUrl, body, codeReq: !!codeReq };
}

async function main() {
  const cdp = new CDP(process.argv[2]);
  await cdp.connect();
  await cdp.enableDomains();

  const a = await run(cdp, 'desktop UA (control)');

  // Switch to Android WebView identity
  await cdp.send('Network.setUserAgentOverride', { userAgent: ANDROID_UA, platform: 'Linux armv8l', userAgentMetadata: META });
  const b = await run(cdp, 'android WebView UA');

  console.log('\nRESULT control_code=' + a.codeReq + ' android_code=' + b.codeReq);
  await cdp.ws.close();
  process.exit(0);
}
main().catch(e => { console.error('Fatal:', e.message); process.exit(1); });
