// Capture the raw 403 /authorize response (body + every header) and decode state.
const { CDP } = require('./harness.js');
const crypto = require('crypto');
const fs = require('fs');

const AUTH = 'https://auth.ankama.com';
const REFERER = 'https://www.dofus-touch.com/';
const DEEPLINK = 'dofustouch://authorized';
const sleep = (ms) => new Promise(r => setTimeout(r, ms));

function b64urlDecode(s) {
  s = s.replace(/-/g, '+').replace(/_/g, '/');
  while (s.length % 4) s += '=';
  try { return Buffer.from(s, 'base64').toString('utf8'); } catch { return null; }
}

async function main() {
  const cdp = new CDP(process.argv[2]);
  await cdp.connect();
  await cdp.enableDomains();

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

  const resps = cdp.getEvents('Network.responseReceived').map(e => e.params);
  const doc = resps.find(x => x.type === 'Document' && x.response.url.includes('/authorize') && x.response.status === 403);
  if (!doc) { console.log('no 403 document captured'); process.exit(1); }

  console.log('=== 403 HEADERS ===');
  for (const [k, v] of Object.entries(doc.response.headers || {})) console.log(`  ${k}: ${String(v).slice(0, 300)}`);

  try {
    const rb = await cdp.send('Network.getResponseBody', { requestId: doc.requestId });
    const rb2 = rb.result || rb;
    const body = rb2.base64Encoded ? Buffer.from(rb2.body, 'base64').toString('utf8') : rb2.body;
    fs.writeFileSync('/tmp/body403.html', body);
    console.log('\n=== 403 BODY (' + body.length + ' bytes) ===');
    console.log(body);
  } catch (e) { console.log('body error:', e.message); }

  // Decode the redirect_uri/state from the 403 URL.
  const u = new URL(doc.response.url);
  const ru = u.searchParams.get('redirect_uri');
  console.log('\n=== redirect_uri param ===\n' + ru);
  try {
    const inner = new URL(ru);
    const st = inner.searchParams.get('state');
    console.log('\nstate raw:', st);
    console.log('state decoded:', b64urlDecode(st));
    const stObj = JSON.parse(b64urlDecode(st));
    if (stObj.state_id) console.log('state_id decoded:', b64urlDecode(stObj.state_id));
  } catch (e) { console.log('state decode err', e.message); }

  await cdp.ws.close();
  process.exit(0);
}
main().catch(e => { console.error('Fatal:', e.message); process.exit(1); });
