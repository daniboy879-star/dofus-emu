// Wait much longer for WAF challenge to auto-solve
const { CDP } = require('./harness.js');

async function main() {
  const cdpUrl = process.argv[2] || null;
  if (!cdpUrl) {
    console.log('Usage: node waf_long_wait.js <CDP_PAGE_URL>');
    process.exit(1);
  }

  const cdp = new CDP(cdpUrl);
  await cdp.connect();
  await cdp.enableDomains();

  for (let i = 0; i < 30; i++) {
    const state = await cdp.eval('document.readyState', true, false);
    if (state === 'complete') break;
    await new Promise(r => setTimeout(r, 500));
  }
  console.log('Page loaded');

  // Create guest token via CDP evaluate (fetch from page context)
  const createResp = await cdp.eval(`
    (() => {
      return fetch('https://auth.ankama.com/token/create-guest', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/x-www-form-urlencoded',
          'Origin': 'https://www.dofus-touch.com',
          'Referer': 'https://www.dofus-touch.com/',
          'X-Requested-With': 'com.ankama.dofustouch'
        },
        body: 'client_id=18'
      }).then(r => r.json()).then(d => d.token)
        .catch(e => { console.error('Create guest failed:', e); return null; });
    })()
  `, true, true);
  console.log('Guest token:', createResp.slice(0,30) + '...');

  const crypto = require('crypto');
  const verifier = crypto.randomBytes(64).toString('base64url');
  const challenge = crypto.createHash('sha256').update(verifier).digest('base64url');
  const redirectUri = 'https://dt-proxy-production-login.ankama-games.com/authorized';

  const authUrl = 'https://auth.ankama.com/login/ankama-guest?' + new URLSearchParams({
    client_id: '18',
    code_challenge: challenge,
    code_challenge_method: 'S256',
    redirect_uri: redirectUri,
    origin_tracker: 'https://www.dofus-touch.com/',
    token: createResp,
  });

  console.log('Navigating to authorize URL...');
  cdp.clearEvents();
  await cdp.send('Page.navigate', { url: authUrl });
  await new Promise(r => setTimeout(r, 5000));

  const start = Date.now();
  while (Date.now() - start < 60000) {
    await new Promise(r => setTimeout(r, 2000));

    const info = await cdp.eval(`
      (() => ({
        url: window.location.href,
        bodyText: document.body.innerText ? document.body.innerText.slice(0,200) : '',
        hasCode: window.location.href.includes('code='),
        hasDofusTouch: window.location.href.includes('dofustouch://'),
        cookies: document.cookie ? document.cookie.slice(0,100) : '',
      }))()
    `, true, false);

    console.log(`[${Math.floor((Date.now()-start)/1000)}s] code=${info.hasCode} dofustouch=${info.hasDofusTouch} cookies=${info.cookies ? 'yes' : 'no'}`);
    console.log(`   ${info.url.slice(0,100)}`);
    console.log(`   ${info.bodyText.slice(0,150)}`);

    if (info.hasCode) {
      const m = info.url.match(/[?&]code=([^&]+)/);
      if (m) {
        console.log('\nSUCCESS! Code:', decodeURIComponent(m[1]));
        console.log('Verifier:', verifier);
        process.exit(0);
      }
    }

    if (info.hasDofusTouch) {
      const m = info.url.match(/code=([^&]+)/);
      if (m) {
        console.log('\nSUCCESS! Code from deep link:', decodeURIComponent(m[1]));
        console.log('Verifier:', verifier);
        process.exit(0);
      }
    }
  }

  console.log('Timeout after 60 seconds');
  process.exit(1);
}

main().catch(e => { console.error('Fatal:', e.message); process.exit(1); });
