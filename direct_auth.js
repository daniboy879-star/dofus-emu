// Direct auth: navigate to authorize URL, handle WAF challenge with retry
const { CDP } = require('./harness.js');
const https = require('https');
const crypto = require('crypto');
const querystring = require('querystring');

function httpPost(url, data) {
  return new Promise((resolve, reject) => {
    const body = querystring.stringify(data);
    const req = https.request(url, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/x-www-form-urlencoded',
        'Content-Length': Buffer.byteLength(body),
        'User-Agent': 'Mozilla/5.0 (Linux; Android 10; SM-A515F Build/QP1A.190711.020) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/112.0.5615.137 Mobile Safari/537.36',
        'Origin': 'https://www.dofus-touch.com',
        'Referer': 'https://www.dofus-touch.com/',
        'X-Requested-With': 'com.ankama.dofustouch'
      }
    }, (res) => {
      let body = '';
      res.on('data', chunk => body += chunk);
      res.on('end', () => resolve({ status: res.statusCode, body }));
    });
    req.on('error', reject);
    req.write(body);
    req.end();
  });
}

async function main() {
  const cdpUrl = process.argv[2] || null;
  if (!cdpUrl) {
    console.log('Usage: node direct_auth.js <CDP_PAGE_URL>');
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

  // Create guest token
  console.log('Creating guest token...');
  const createResp = await httpPost('https://auth.ankama.com/token/create-guest', { client_id: '18' });
  if (createResp.status !== 200) {
    console.log('Failed:', createResp.body.slice(0,200));
    process.exit(1);
  }
  const guestToken = JSON.parse(createResp.body).token;
  console.log('Guest token:', guestToken.slice(0,30) + '...');

  // PKCE
  const verifier = crypto.randomBytes(64).toString('base64url');
  const challenge = crypto.createHash('sha256').update(verifier).digest('base64url');
  const redirectUri = 'https://dt-proxy-production-login.ankama-games.com/authorized';

  // WAF retry loop (like Windows OAuthLoginForm)
  for (let attempt = 0; attempt < 5; attempt++) {
    console.log(`\n--- WAF attempt ${attempt + 1}/5 ---`);

    const authUrl = 'https://auth.ankama.com/login/ankama-guest?' + new URLSearchParams({
      client_id: '18',
      code_challenge: challenge,
      code_challenge_method: 'S256',
      redirect_uri: redirectUri,
      origin_tracker: 'https://www.dofus-touch.com/',
      token: guestToken,
    });

    console.log('Navigating:', authUrl.slice(0,120) + '...');
    cdp.clearEvents();
    await cdp.send('Page.navigate', { url: authUrl });
    await new Promise(r => setTimeout(r, 5000));

    // Check page state
    const info = await cdp.eval(`
      (() => ({
        url: window.location.href,
        title: document.title,
        bodyText: document.body.innerText ? document.body.innerText.slice(0,300) : '',
        hasCode: window.location.href.includes('code='),
        hasDofusTouch: window.location.href.includes('dofustouch://'),
        hasError: document.body.innerText ? document.body.innerText.includes('ERROR') : false,
        hasChallengeScript: document.documentElement.innerHTML ? document.documentElement.innerHTML.includes('awswaf.com') : false,
        cookies: document.cookie ? document.cookie.slice(0,200) : '',
      }))()
    `, true, false);

    console.log(`State: code=${info.hasCode} dofustouch=${info.hasDofusTouch} error=${info.hasError} challengeScript=${info.hasChallengeScript} cookies=${info.cookies ? 'yes' : 'no'}`);
    console.log(`URL: ${info.url.slice(0,120)}`);
    console.log(`Body: ${info.bodyText.slice(0,200)}`);

    if (info.hasCode) {
      const m = info.url.match(/[?&]code=([^&]+)/);
      if (m) {
        console.log('SUCCESS! Code:', decodeURIComponent(m[1]));
        console.log('Verifier:', verifier);
        process.exit(0);
      }
    }

    if (info.hasDofusTouch) {
      const m = info.url.match(/code=([^&]+)/);
      if (m) {
        console.log('SUCCESS! Code from deep link:', decodeURIComponent(m[1]));
        console.log('Verifier:', verifier);
        process.exit(0);
      }
    }

    // Check network events for WAF challenge
    const respEvents = cdp.getEvents('Network.responseReceived');
    for (const e of respEvents) {
      const resp = e.params.response || {};
      const url = resp.url || '';
      if (url.includes('auth.ankama.com/login/ankama-guest')) {
        console.log(`Network: ${resp.status} ${url.slice(0,100)}`);
        if (resp.headers && resp.headers['x-amzn-waf-action']) {
          console.log(`  x-amzn-waf-action: ${resp.headers['x-amzn-waf-action']}`);
        }
        if (resp.headers && resp.headers['set-cookie']) {
          console.log(`  set-cookie: ${String(resp.headers['set-cookie']).slice(0,200)}`);
        }
      }
    }

    // Wait for challenge.js to execute (4.5s like Windows)
    console.log('Waiting 4.5s for WAF challenge to resolve...');
    await new Promise(r => setTimeout(r, 4500));

    // Re-check after wait
    const info2 = await cdp.eval(`
      (() => ({
        url: window.location.href,
        hasCode: window.location.href.includes('code='),
        hasDofusTouch: window.location.href.includes('dofustouch://'),
        cookies: document.cookie ? document.cookie.slice(0,200) : '',
      }))()
    `, true, false);

    console.log(`After wait: code=${info2.hasCode} dofustouch=${info2.hasDofusTouch} cookies=${info2.cookies ? 'yes' : 'no'}`);
    console.log(`URL: ${info2.url.slice(0,120)}`);

    if (info2.hasCode) {
      const m = info2.url.match(/[?&]code=([^&]+)/);
      if (m) {
        console.log('SUCCESS! Code:', decodeURIComponent(m[1]));
        console.log('Verifier:', verifier);
        process.exit(0);
      }
    }

    if (info2.hasDofusTouch) {
      const m = info2.url.match(/code=([^&]+)/);
      if (m) {
        console.log('SUCCESS! Code from deep link:', decodeURIComponent(m[1]));
        console.log('Verifier:', verifier);
        process.exit(0);
      }
    }
  }

  console.log('Failed after 5 WAF attempts');
  process.exit(1);
}

main().catch(e => { console.error('Fatal:', e.message); process.exit(1); });
