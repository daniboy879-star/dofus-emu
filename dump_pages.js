// Dump the raw HTML of the 200 guest page (JS paused) and the 403 app-error page.
const { CDP } = require('./harness.js');
const crypto = require('crypto');
const fs = require('fs');

const AUTH = 'https://auth.ankama.com';
const REFERER = 'https://www.dofus-touch.com/';
const DEEPLINK = 'dofustouch://authorized';
const sleep = (ms) => new Promise(r => setTimeout(r, ms));

async function main() {
  const cdp = new CDP(process.argv[2]);
  await cdp.connect();
  await cdp.enableDomains();
  await cdp.send('Emulation.setScriptExecutionDisabled', { value: false });

  await cdp.send('Page.navigate', { url: AUTH + '/login/ankama-guest?client_id=18' });
  await sleep(3000);
  const r = await cdp.eval(`(async()=>{const r=await fetch('/token/create-guest',{method:'POST',headers:{'content-type':'application/x-www-form-urlencoded'},body:'client_id=18',credentials:'include'});return {s:r.status,t:await r.text()};})()`, true, true);
  const token = JSON.parse(r.t).token;
  const verifier = crypto.randomBytes(48).toString('base64url');
  const challenge = crypto.createHash('sha256').update(verifier).digest('base64');
  const p = new URLSearchParams({ client_id: '18', code_challenge: challenge, redirect_uri: DEEPLINK, origin_tracker: REFERER, token });
  const url = `${AUTH}/login/ankama-guest?${p.toString()}`;

  // Freeze JS so the 200 page cannot auto-navigate; capture its raw HTML.
  await cdp.send('Emulation.setScriptExecutionDisabled', { value: true });
  await cdp.send('Page.navigate', { url });
  await sleep(2500);
  const html200 = await cdp.eval('document.documentElement.outerHTML', true, false);
  fs.writeFileSync('/tmp/page200.html', html200 || '');
  console.log('=== 200 PAGE (' + (html200 ? html200.length : 0) + ' bytes) ===');
  console.log((html200 || '').slice(0, 2500));

  // Let JS run -> navigates to authorize -> 403 app error page.
  await cdp.send('Emulation.setScriptExecutionDisabled', { value: false });
  await sleep(5000);
  const loc = await cdp.eval('location.href', true, false);
  const html403 = await cdp.eval('document.documentElement.outerHTML', true, false);
  fs.writeFileSync('/tmp/page403.html', html403 || '');
  console.log('\n=== 403 PAGE loc=' + loc + ' (' + (html403 ? html403.length : 0) + ' bytes) ===');
  console.log((html403 || '').slice(0, 3000));

  await cdp.ws.close();
  process.exit(0);
}
main().catch(e => { console.error('Fatal:', e.message); process.exit(1); });
