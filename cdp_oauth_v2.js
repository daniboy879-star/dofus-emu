// OAuth flow v2: create guest token from Node.js, then navigate browser through auth flow
const { CDP, cdpFindPageTarget } = require('./harness.js');
const https = require('https');

function httpPost(url, data) {
  return new Promise((resolve, reject) => {
    const body = require('querystring').stringify(data);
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
      let data = '';
      res.on('data', chunk => data += chunk);
      res.on('end', () => resolve({ status: res.statusCode, body: data, headers: res.headers }));
    });
    req.on('error', reject);
    req.write(body);
    req.end();
  });
}

async function main() {
  const url = cdpFindPageTarget();
  if (!url) {
    console.log('No page target found');
    process.exit(1);
  }

  const cdp = new CDP(url);
  await cdp.connect();
  await cdp.enableDomains();

  // Wait for page load
  for (let i = 0; i < 30; i++) {
    const state = await cdp.eval('document.readyState', true, false);
    if (state === 'complete') break;
    await new Promise(r => setTimeout(r, 500));
  }
  console.log('Page loaded');

  // Step 1: Create guest token from Node.js
  console.log('[1/4] Creating guest token...');
  const createResp = await httpPost('https://auth.ankama.com/token/create-guest', { client_id: '18' });
  console.log('   Status:', createResp.status);
  if (createResp.status !== 200) {
    console.log('   Failed:', createResp.body.slice(0, 200));
    process.exit(1);
  }
  const guestToken = JSON.parse(createResp.body).token;
  console.log('   Token:', guestToken.slice(0, 30) + '...');

  // Step 2: PKCE
  console.log('[2/4] Generating PKCE...');
  const crypto = require('crypto');
  const verifier = crypto.randomBytes(64).toString('base64url');
  const challenge = crypto.createHash('sha256').update(verifier).digest('base64url');

  // Step 3: Navigate browser to login page first (establish session), then authorize
  console.log('[3/4] Navigating to Ankama login page...');
  await cdp.send('Page.navigate', { url: 'https://auth.ankama.com/login' });
  await new Promise(r => setTimeout(r, 3000));

  const loc1 = await cdp.eval('window.location.href', true, false);
  console.log('   After login nav:', loc1.slice(0, 100));

  // Step 4: Navigate to authorize URL
  const redirectUri = 'https://dt-proxy-production-login.ankama-games.com/authorized';
  const authUrl = 'https://auth.ankama.com/login/ankama-guest?' + new URLSearchParams({
    client_id: '18',
    code_challenge: challenge,
    code_challenge_method: 'S256',
    redirect_uri: redirectUri,
    origin_tracker: 'https://www.dofus-touch.com/',
    token: guestToken,
  });

  console.log('[4/4] Navigating to authorize URL...');
  cdp.clearEvents();
  await cdp.send('Page.navigate', { url: authUrl });

  // Watch for results
  for (let i = 0; i < 30; i++) {
    await new Promise(r => setTimeout(r, 1000));
    const loc = await cdp.eval('window.location.href', true, false);
    console.log(i + ':', loc.slice(0, 150));

    if (loc.includes('code=')) {
      console.log('FOUND code in URL:', loc);
      const m = loc.match(/[?&]code=([^&]+)/);
      if (m) {
        console.log('CODE:', decodeURIComponent(m[1]));
        console.log('VERIFIER:', verifier);
      }
      break;
    }

    const bodyText = await cdp.eval('document.body.innerText || ""', true, false);
    if (bodyText && bodyText.includes('ERROR')) {
      console.log('ERROR PAGE:', bodyText.slice(0, 300));
      break;
    }
  }

  // Check HTTP responses
  const respEvents = cdp.getEvents('Network.responseReceived');
  for (const e of respEvents) {
    const params = e.params || {};
    const resp = params.response || {};
    if (resp.url.includes('auth.ankama.com')) {
      console.log('RESP:', resp.status, resp.url.slice(0, 100));
      if (resp.status >= 300 && resp.status < 400 && resp.headers && resp.headers.location) {
        console.log('   REDIRECT TO:', resp.headers.location);
      }
    }
  }

  process.exit(0);
}

main().catch(e => { console.error('Fatal:', e.message); process.exit(1); });
