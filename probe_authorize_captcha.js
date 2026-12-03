// Get a valid /authorize href (desktop UA), then request it under Android UA
// to see whether /authorize is CAPTCHA-gated ("Let's confirm you are human").
const { CDP } = require('./harness.js');
const crypto = require('crypto');
const fs = require('fs');

const AUTH = 'https://auth.ankama.com';
const REFERER = 'https://www.dofus-touch.com/';
const DEEPLINK = 'dofustouch://authorized';
const sleep = (ms) => new Promise(r => setTimeout(r, ms));
const ANDROID_UA = 'Mozilla/5.0 (Linux; Android 10; SM-A515F Build/QP1A.190711.020; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/112.0.5615.137 Mobile Safari/537.36';
const META = { brands: [{ brand: 'Chromium', version: '112' }, { brand: 'Google Chrome', version: '112' }], fullVersion: '112.0.5615.137', platform: 'Android', platformVersion: '10', architecture: '', model: 'SM-A515F', mobile: true };

async function describe(cdp, label) {
  const info = await cdp.eval(`(function(){
    const ifr=[...document.querySelectorAll('iframe')].map(f=>f.src||'(inline)');
    const btns=[...document.querySelectorAll('button,a.btn,input[type=submit],[role=button]')].map(b=>(b.innerText||b.value||'').trim().slice(0,40)).filter(Boolean);
    return {url:location.href, title:document.title, text:((document.body&&document.body.innerText)||'').replace(/\\s+/g,' ').slice(0,240), iframes:ifr, buttons:btns.slice(0,12)};
  })()`, true, false);
  console.log(`\n===== ${label} =====`);
  console.log(JSON.stringify(info, null, 2));
  return info;
}

async function shot(cdp, file) {
  try {
    const r = await cdp.send('Page.captureScreenshot', { format: 'png' });
    const d = (r.result || r);
    if (d.data) { fs.writeFileSync(file, Buffer.from(d.data, 'base64')); console.log('screenshot:', file); }
  } catch (e) { console.log('shot err', e.message); }
}

async function main() {
  const cdp = new CDP(process.argv[2]);
  await cdp.connect();
  await cdp.enableDomains();

  // desktop -> valid authorize href
  await cdp.send('Network.setUserAgentOverride', { userAgent: 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36', platform: 'Linux' });
  await cdp.send('Page.navigate', { url: AUTH + '/login/ankama-guest?client_id=18' });
  await sleep(2500);
  const r = await cdp.eval(`(async()=>{const r=await fetch('/token/create-guest',{method:'POST',headers:{'content-type':'application/x-www-form-urlencoded'},body:'client_id=18',credentials:'include'});return {s:r.status,t:await r.text()};})()`, true, true);
  const token = JSON.parse(r.t).token;
  const verifier = crypto.randomBytes(48).toString('base64url');
  const challenge = crypto.createHash('sha256').update(verifier).digest('base64');
  const p = new URLSearchParams({ client_id: '18', code_challenge: challenge, redirect_uri: DEEPLINK, origin_tracker: REFERER, token });
  const url = `${AUTH}/login/ankama-guest?${p.toString()}`;

  await cdp.send('Emulation.setScriptExecutionDisabled', { value: true });
  await cdp.send('Page.navigate', { url });
  await sleep(2500);
  const href = await cdp.eval(`(function(){const a=document.querySelector('a.btn');return a?a.href:null;})()`, true, false);
  console.log('authorize href:', href ? href.slice(0, 120) + '...' : null);
  await cdp.send('Emulation.setScriptExecutionDisabled', { value: false });
  if (!href) { console.log('no href'); process.exit(1); }

  // desktop baseline: request the href
  cdp.clearEvents();
  await cdp.send('Page.navigate', { url: href });
  await sleep(6000);
  await describe(cdp, 'authorize under DESKTOP UA');

  // switch to android and request the same href
  await cdp.send('Network.setUserAgentOverride', { userAgent: ANDROID_UA, platform: 'Linux armv8l', userAgentMetadata: META });
  cdp.clearEvents();
  await cdp.send('Page.navigate', { url: href });
  await sleep(7000);
  const a = await describe(cdp, 'authorize under ANDROID UA');
  await shot(cdp, '/tmp/authorize_android.png');

  const resps = cdp.getEvents('Network.responseReceived').map(e => e.params).filter(x => x.type === 'Document');
  console.log('\nresponses:');
  for (const rp of resps) console.log(`  ${rp.response.status} ${rp.response.url.slice(0, 90)} x-cache=${(rp.response.headers||{})['x-cache'] || ''}`);

  await cdp.ws.close();
  process.exit(0);
}
main().catch(e => { console.error('Fatal:', e.message); process.exit(1); });
