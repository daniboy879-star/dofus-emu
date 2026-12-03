// Same-context guest auth matrix. Everything runs in ONE tab / ONE cookie jar,
// from the auth.ankama.com origin, mirroring the real game client.
// Captures the real /login/ankama-guest response status + headers + Location.
const { CDP } = require('./harness.js');
const crypto = require('crypto');

const AUTH = 'https://auth.ankama.com';
const DEEPLINK = 'dofustouch://authorized';
const BROWSERLINK = 'https://dt-proxy-production-login.ankama-games.com/authorized';
const REFERER = 'https://www.dofus-touch.com/';

const sleep = (ms) => new Promise(r => setTimeout(r, ms));

function pkce() {
  const verifier = crypto.randomBytes(48).toString('base64url');
  const challenge = crypto.createHash('sha256').update(verifier).digest('base64');
  return { verifier, challenge };
}

async function main() {
  const cdpUrl = process.argv[2];
  if (!cdpUrl) { console.log('usage: node auth_matrix.js <CDP_PAGE_URL>'); process.exit(1); }
  const cdp = new CDP(cdpUrl);
  await cdp.connect();
  await cdp.enableDomains();

  // 1) Put the tab on the auth origin so same-origin fetch carries its cookies.
  await cdp.send('Page.navigate', { url: AUTH + '/login/ankama-guest?client_id=18' });
  await sleep(4000);
  const cur = await cdp.eval('location.origin', true, false);
  console.log('tab origin:', cur);

  // 2) create-guest from page context (same cookie jar as the authorize nav)
  const mk = async () => {
    const r = await cdp.eval(`
      (async () => {
        const res = await fetch('/token/create-guest', {
          method: 'POST',
          headers: { 'content-type': 'application/x-www-form-urlencoded' },
          body: 'client_id=18',
          credentials: 'include'
        });
        const txt = await res.text();
        return { status: res.status, txt: txt.slice(0, 120) };
      })()
    `, true, true);
    try { return { status: r.status, token: JSON.parse(r.txt).token }; }
    catch (e) { return { status: r.status, token: null, raw: r.txt }; }
  };
  const cg = await mk();
  console.log('create-guest:', cg.status, cg.token ? cg.token.slice(0, 20) + '...' : cg.raw);

  const combos = [
    { name: 'deepLink  +method', redirect: DEEPLINK, method: true },
    { name: 'deepLink  -method', redirect: DEEPLINK, method: false },
    { name: 'browser   +method', redirect: BROWSERLINK, method: true },
    { name: 'browser   -method', redirect: BROWSERLINK, method: false },
  ];

  for (const c of combos) {
    const { verifier, challenge } = pkce();
    const t = await mk();
    if (!t.token) { console.log(`\n[${c.name}] create-guest failed: ${t.status} ${t.raw}`); continue; }

    const p = new URLSearchParams({
      client_id: '18',
      code_challenge: challenge,
      redirect_uri: c.redirect,
      origin_tracker: REFERER,
      token: t.token,
    });
    if (c.method) p.set('code_challenge_method', 'S256');
    const url = `${AUTH}/login/ankama-guest?${p.toString()}`;

    cdp.clearEvents();
    await cdp.send('Page.navigate', { url });
    await sleep(7000);

    // Collect network evidence for this navigation.
    const reqs = cdp.getEvents('Network.requestWillBeSent').map(e => e.params);
    const resps = cdp.getEvents('Network.responseReceived').map(e => e.params);
    const finalUrl = await cdp.eval('location.href', true, false);
    const body = await cdp.eval('(document.body && document.body.innerText || "").slice(0,80)', true, false);

    const docResp = resps.filter(r => r.type === 'Document');
    console.log(`\n[${c.name}] token=${t.token.slice(0,12)}... verifier=${verifier.slice(0,10)}...`);
    for (const r of docResp) {
      const h = r.response.headers || {};
      console.log(`  ${r.response.status} ${r.response.url.slice(0, 90)}`);
      if (h.location) console.log('    location:', h.location.slice(0, 140));
      if (h['x-amzn-waf-action']) console.log('    x-amzn-waf-action:', h['x-amzn-waf-action']);
      if (h['x-amzn-requestid']) console.log('    requestid:', h['x-amzn-requestid']);
    }
    const redirects = reqs.filter(r => r.redirectResponse).map(r => `${r.redirectResponse.status} -> ${r.request.url}`);
    redirects.slice(0, 6).forEach(x => console.log('    redir:', x.slice(0, 150)));
    const codeUrl = reqs.find(r => /[?&]code=/.test(r.request.url));
    if (codeUrl) console.log('  *** CODE URL:', codeUrl.request.url.slice(0, 200));
    console.log('  final:', finalUrl.slice(0, 120));
    console.log('  body :', JSON.stringify(body));
    if (finalUrl !== url) console.log('  !! final differs from requested (redirect followed)');
  }

  await cdp.ws.close();
  process.exit(0);
}
main().catch(e => { console.error('Fatal:', e.message); process.exit(1); });
