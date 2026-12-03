// Test: does the app's built-in init.js disguise + the client UA let /authorize pass?
const { CDP } = require('./harness.js');
const fs = require('fs');
const crypto = require('crypto');
const sleep = (ms) => new Promise(r => setTimeout(r, ms));

const MOBILE_UA = 'Mozilla/5.0 (Linux; Android 10; SM-A515F Build/QP1A.190711.020; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/83.0.4103.106 Mobile Safari/537.36';
const META = {
  brands: [{ brand: 'Android WebView', version: '83' }, { brand: 'Chromium', version: '83' }, { brand: 'Not(A:Brand', version: '99' }],
  fullVersion: '83.0.4103.106',
  platform: 'Android',
  platformVersion: '10',
  architecture: '',
  model: 'SM-A515F',
  mobile: true
};

async function main() {
  const port = process.argv[2];
  const initJs = fs.readFileSync('desktop/client/www/js/init.js', 'utf8');

  // fresh guest token + login URL
  const tokenResp = await fetch('https://auth.ankama.com/token/create-guest', {
    method: 'POST', headers: { 'content-type': 'application/x-www-form-urlencoded' }, body: 'client_id=18'
  });
  const token = (await tokenResp.json()).token;
  const verifier = crypto.randomBytes(48).toString('base64url');
  const challenge = crypto.createHash('sha256').update(verifier).digest('base64url');
  const loginUrl = 'https://auth.ankama.com/login/ankama-guest?' + new URLSearchParams({
    client_id: '18', code_challenge: challenge, redirect_uri: 'dofustouch://authorized',
    origin_tracker: 'https://www.dofus-touch.com/', token
  }).toString();
  console.log('token ok, challenge', challenge.slice(0, 12));

  const list = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
  const page = list.find(t => t.type === 'page');
  const cdp = new CDP(page.webSocketDebuggerUrl);
  await cdp.connect();

  await cdp.send('Network.setUserAgentOverride', { userAgent: MOBILE_UA, platform: 'Linux armv8l', userAgentMetadata: META });
  await cdp.send('Page.addScriptToEvaluateOnNewDocument', { source: initJs });
  const nav = await cdp.send('Page.navigate', { url: loginUrl });
  console.log('navigate:', JSON.stringify(nav.result || nav).slice(0, 160));

  for (let i = 0; i < 16; i++) {
    await sleep(1000);
    const r = await cdp.send('Runtime.evaluate', { expression: 'location.href', returnByValue: true });
    const url = (r.result && r.result.result && r.result.result.value) || '';
    let okUrl=false;
    try { if (/^dofustouch:\/\/authorized/.test(url)) okUrl=true; else { let u=new URL(url); if (u.pathname==='/login-authorized' && u.searchParams.get('code')) okUrl=true; } } catch(e){}
    if (okUrl) { console.log('REACHED', url.slice(0, 400)); break; }
    if (i === 5 || i === 10 || i === 15) {
      const t = await cdp.send('Runtime.evaluate', { expression: "({t:document.title,x:((document.body&&document.body.innerText)||'').replace(/\\s+/g,' ').slice(0,200)})", returnByValue: true });
      console.log(i, url.slice(0, 140), JSON.stringify((t.result && t.result.result && t.result.result.value) || {}));
    }
  }
  try {
    const shot = await cdp.send('Page.captureScreenshot', { format: 'png' });
    const d = shot.result || shot;
    if (d.data) fs.writeFileSync('/tmp/spoof_auth.png', Buffer.from(d.data, 'base64'));
    console.log('shot /tmp/spoof_auth.png');
  } catch (e) { console.log('shot err', e.message); }
  await cdp.ws.close();
  process.exit(0);
}
main().catch(e => { console.error('FATAL', e.message); process.exit(1); });
