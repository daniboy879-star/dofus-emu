// Same-context variant: create the guest token FROM the OAuth browser, then authorize.
const { CDP } = require('./harness.js');
const fs = require('fs');
const crypto = require('crypto');
const sleep = (ms) => new Promise(r => setTimeout(r, ms));

(async () => {
  const port = process.argv[2];
  const verifier = crypto.randomBytes(48).toString('base64url');
  const challenge = crypto.createHash('sha256').update(verifier).digest('base64url');

  const list = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
  const page = list.find(t => t.type === 'page');
  const cdp = new CDP(page.webSocketDebuggerUrl);
  await cdp.connect();

  // token created by the page itself (same origin/cookies/UA as the authorize request)
  const r = await cdp.send('Runtime.evaluate', {
    expression: `(async()=>{const r=await fetch('/token/create-guest',{method:'POST',headers:{'content-type':'application/x-www-form-urlencoded'},body:'client_id=18'});return r.status+' '+await r.text();})()`,
    awaitPromise: true, returnByValue: true
  });
  const out = (r.result && r.result.result && r.result.result.value) || '';
  console.log('create-guest in page:', out.slice(0, 120));
  let token = '';
  try { token = JSON.parse(out.slice(out.indexOf(' ') + 1)).token; } catch (e) {}
  if (!token) { console.log('no token'); process.exit(1); }

  const loginUrl = 'https://auth.ankama.com/login/ankama-guest?' + new URLSearchParams({
    client_id: '18', code_challenge: challenge, redirect_uri: 'dofustouch://authorized',
    origin_tracker: 'https://www.dofus-touch.com/', token
  }).toString();
  await cdp.send('Page.navigate', { url: loginUrl });

  for (let i = 0; i < 16; i++) {
    await sleep(1000);
    const u = await cdp.send('Runtime.evaluate', { expression: 'location.href', returnByValue: true });
    const url = (u.result && u.result.result && u.result.result.value) || '';
    let ok = false;
    try { if (/^dofustouch:\/\/authorized/.test(url)) ok = true; else { const x = new URL(url); if (x.pathname === '/login-authorized' && x.searchParams.get('code')) ok = true; } } catch (e) {}
    if (ok) { console.log('REACHED', url.slice(0, 300)); break; }
    if (i === 5 || i === 10 || i === 15) {
      const t = await cdp.send('Runtime.evaluate', { expression: "({t:document.title,x:((document.body&&document.body.innerText)||'').replace(/\\s+/g,' ').slice(0,180)})", returnByValue: true });
      console.log(i, url.slice(0, 120), JSON.stringify((t.result && t.result.result && t.result.result.value) || {}));
    }
  }
  const shot = await cdp.send('Page.captureScreenshot', { format: 'png' });
  const d = shot.result || shot;
  if (d.data) fs.writeFileSync('/tmp/spoof_auth2.png', Buffer.from(d.data, 'base64'));
  console.log('shot /tmp/spoof_auth2.png');
  await cdp.ws.close();
  process.exit(0);
})().catch(e => { console.error('FATAL', e.message); process.exit(1); });
