// Navigate under the client's Android WebView identity and surface the WAF human check.
const { CDP } = require('./harness.js');
const fs = require('fs');
const crypto = require('crypto');
const sleep = (ms) => new Promise(r => setTimeout(r, ms));

const MOBILE_UA = 'Mozilla/5.0 (Linux; Android 10; SM-A515F Build/QP1A.190711.020; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/83.0.4103.106 Mobile Safari/537.36';
const META = { brands: [{ brand: 'Android WebView', version: '83' }, { brand: 'Chromium', version: '83' }, { brand: 'Not(A:Brand', version: '99' }], fullVersion: '83.0.4103.106', platform: 'Android', platformVersion: '10', architecture: '', model: 'SM-A515F', mobile: true };

(async () => {
  const port = process.argv[2];
  const initJs = fs.readFileSync('desktop/client/www/js/init.js', 'utf8');
  const verifier = crypto.randomBytes(48).toString('base64url');
  const challenge = crypto.createHash('sha256').update(verifier).digest('base64url');

  const list = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
  const page = list.find(t => t.type === 'page');
  const cdp = new CDP(page.webSocketDebuggerUrl);
  await cdp.connect();
  await cdp.send('Network.enable');
  await cdp.send('Network.setUserAgentOverride', { userAgent: MOBILE_UA, platform: 'Linux armv8l', userAgentMetadata: META });
  await cdp.send('Page.addScriptToEvaluateOnNewDocument', { source: initJs });

  await cdp.send('Page.navigate', { url: 'https://auth.ankama.com/' });
  await sleep(1500);
  const r = await cdp.send('Runtime.evaluate', {
    expression: `(async()=>{const r=await fetch('/token/create-guest',{method:'POST',headers:{'content-type':'application/x-www-form-urlencoded'},body:'client_id=18'});return r.status+' '+await r.text();})()`,
    awaitPromise: true, returnByValue: true
  });
  const out = (r.result && r.result.result && r.result.result.value) || '';
  let token = '';
  try { token = JSON.parse(out.slice(out.indexOf(' ') + 1)).token; } catch (e) {}
  console.log('token', token ? 'ok' : 'NONE');

  const loginUrl = 'https://auth.ankama.com/login/ankama-guest?' + new URLSearchParams({
    client_id: '18', code_challenge: challenge, redirect_uri: 'dofustouch://authorized',
    origin_tracker: 'https://www.dofus-touch.com/', token
  }).toString();

  cdp.events.length = 0;
  await cdp.send('Page.navigate', { url: loginUrl });
  await sleep(7000);

  const st = await cdp.send('Runtime.evaluate', {
    expression: `({url:location.href,title:document.title,text:((document.body&&document.body.innerText)||'').replace(/\\s+/g,' ').slice(0,260),frames:[...document.querySelectorAll('iframe')].map(f=>f.src.slice(0,100))})`,
    returnByValue: true
  });
  console.log('STATE', JSON.stringify((st.result && st.result.result && st.result.result.value) || {}, null, 2));
  for (const ev of cdp.events) {
    if (ev.method === 'Network.responseReceived' && /authorize|login-authorized/.test(ev.params.response.url)) {
      console.log('NET', ev.params.response.status, ev.params.response.url.slice(0, 120), 'waf=', (ev.params.response.headers || {})['x-amzn-waf-action']);
    }
  }
  const shot = await cdp.send('Page.captureScreenshot', { format: 'png' });
  const d = shot.result || shot;
  if (d.data) fs.writeFileSync('/tmp/captcha_grid2.png', Buffer.from(d.data, 'base64'));
  console.log('shot /tmp/captcha_grid2.png');
  await cdp.ws.close();
  process.exit(0);
})().catch(e => { console.error('FATAL', e.message); process.exit(1); });
