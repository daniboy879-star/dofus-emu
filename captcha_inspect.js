// Inspect the AWS WAF CAPTCHA on /authorize: fingerprint + advance "Begin".
const { CDP } = require('./harness.js');
const crypto = require('crypto');
const fs = require('fs');

const AUTH = 'https://auth.ankama.com';
const REFERER = 'https://www.dofus-touch.com/';
const DEEPLINK = 'dofustouch://authorized';
const sleep = (ms) => new Promise(r => setTimeout(r, ms));
const ANDROID_UA = 'Mozilla/5.0 (Linux; Android 10; SM-A515F Build/QP1A.190711.020; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/112.0.5615.137 Mobile Safari/537.36';
const META = { brands: [{ brand: 'Chromium', version: '112' }, { brand: 'Google Chrome', version: '112' }], fullVersion: '112.0.5615.137', platform: 'Android', platformVersion: '10', architecture: '', model: 'SM-A515F', mobile: true };

async function snap(cdp, file) {
  try { const r = await cdp.send('Page.captureScreenshot', { format: 'png' }); const d = r.result || r; if (d.data) { fs.writeFileSync(file, Buffer.from(d.data, 'base64')); console.log('  shot:', file); } } catch (e) { console.log('  shot err', e.message); }
}

async function main() {
  const cdp = new CDP(process.argv[2]);
  await cdp.connect();
  await cdp.enableDomains();

  // generate authorize href under desktop UA
  await cdp.send('Network.setUserAgentOverride', { userAgent: 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36', platform: 'Linux' });
  await cdp.send('Page.navigate', { url: AUTH + '/login/ankama-guest?client_id=18' });
  await sleep(2500);
  const r = await cdp.eval(`(async()=>{const r=await fetch('/token/create-guest',{method:'POST',headers:{'content-type':'application/x-www-form-urlencoded'},body:'client_id=18',credentials:'include'});return {s:r.status,t:await r.text()};})()`, true, true);
  const token = JSON.parse(r.t).token;
  const verifier = crypto.randomBytes(48).toString('base64url');
  const challenge = crypto.createHash('sha256').update(verifier).digest('base64');
  const url = `${AUTH}/login/ankama-guest?${new URLSearchParams({ client_id: '18', code_challenge: challenge, redirect_uri: DEEPLINK, origin_tracker: REFERER, token }).toString()}`;
  await cdp.send('Emulation.setScriptExecutionDisabled', { value: true });
  await cdp.send('Page.navigate', { url });
  await sleep(2500);
  const href = await cdp.eval(`(function(){const a=document.querySelector('a.btn');return a?a.href:null;})()`, true, false);
  await cdp.send('Emulation.setScriptExecutionDisabled', { value: false });
  console.log('href ok:', !!href);

  // automation fingerprint under desktop
  const fp = await cdp.eval(`(function(){
    let gl=''; try{const c=document.createElement('canvas');const g=c.getContext('webgl');const e=g.getExtension('WEBGL_debug_renderer_info');gl=g.getParameter(e.UNMASKED_VENDOR_WEBGL)+' / '+g.getParameter(e.UNMASKED_RENDERER_WEBGL);}catch(e){gl='err';}
    return {webdriver:navigator.webdriver, plugins:navigator.plugins.length, languages:navigator.languages.join(','), chrome:typeof window.chrome, hc:navigator.hardwareConcurrency, dm:navigator.deviceMemory, gl, ua:navigator.userAgent};
  })()`, true, false);
  console.log('desktop fingerprint:', JSON.stringify(fp));

  // android -> captcha
  await cdp.send('Network.setUserAgentOverride', { userAgent: ANDROID_UA, platform: 'Linux armv8l', userAgentMetadata: META });
  await cdp.send('Page.navigate', { url: href });
  await sleep(6000);
  console.log('\nCAPTCHA page title:', await cdp.eval('document.title', true, false));
  await snap(cdp, '/tmp/captcha_0.png');

  // click Begin
  const clicked = await cdp.eval(`(function(){
    const b=[...document.querySelectorAll('button,a,[role=button]')].find(x=>/begin/i.test((x.innerText||'').trim()));
    if(!b) return 'no-begin';
    const r=b.getBoundingClientRect(); b.click();
    return 'clicked '+Math.round(r.x+r.width/2)+','+Math.round(r.y+r.height/2);
  })()`, true, false);
  console.log('begin:', clicked);
  await sleep(5000);
  const dom = await cdp.eval(`(function(){
    const ifr=[...document.querySelectorAll('iframe')].map(f=>({src:f.src, w:f.width, h:f.height}));
    const imgs=[...document.querySelectorAll('img')].map(i=>i.src.slice(0,80)).slice(0,10);
    const txt=((document.body&&document.body.innerText)||'').replace(/\\s+/g,' ').slice(0,300);
    const btns=[...document.querySelectorAll('button,a,[role=button],input')].map(b=>((b.innerText||b.value||b.type||'')).trim().slice(0,30)).filter(Boolean).slice(0,15);
    return {url:location.href, title:document.title, text:txt, iframes:ifr, imgs, buttons:btns};
  })()`, true, false);
  console.log('\nafter Begin:', JSON.stringify(dom, null, 2));
  await snap(cdp, '/tmp/captcha_1.png');

  await cdp.ws.close();
  process.exit(0);
}
main().catch(e => { console.error('Fatal:', e.message); process.exit(1); });
