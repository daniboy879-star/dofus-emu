// Two-step auth: navigate to challenge page first, let challenge.js set cookies,
// then navigate to authorize URL with token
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
    console.log('Usage: node two_step_auth.js <CDP_PAGE_URL>');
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

  // Step 1: Navigate to challenge page WITHOUT token parameter
  const challengeUrl = 'https://auth.ankama.com/login/ankama-guest?' + new URLSearchParams({
    client_id: '18',
    code_challenge: challenge,
    code_challenge_method: 'S256',
    redirect_uri: redirectUri,
    origin_tracker: 'https://www.dofus-touch.com/',
  });
  console.log('Step 1: Navigating to challenge page (without token)...');
  cdp.clearEvents();
  await cdp.send('Page.navigate', { url: challengeUrl });
  await new Promise(r => setTimeout(r, 5000));

  // Check cookies after challenge page loads
  const cookies1 = await cdp.send('Network.getCookies', { urls: ['https://auth.ankama.com/'] });
  console.log('Cookies after challenge page:', cookies1.cookies ? cookies1.cookies.length : 0);
  for (const c of (cookies1.cookies || [])) {
    console.log(`  ${c.name}=${c.value.slice(0,30)}...`);
  }

  // Check page state
  const pageState = await cdp.eval(`
    (() => ({
      url: window.location.href,
      bodyText: document.body.innerText ? document.body.innerText.slice(0,200) : '',
      hasGokuProps: typeof window.gokuProps !== 'undefined',
      cookies: document.cookie ? document.cookie : '',
    }))()
  `, true, false);
  console.log('Page state:', JSON.stringify(pageState));

  // Wait for challenge.js to potentially set more cookies
  console.log('Waiting 8s for challenge.js to set cookies...');
  await new Promise(r => setTimeout(r, 8000));

  const cookies2 = await cdp.send('Network.getCookies', { urls: ['https://auth.ankama.com/'] });
  console.log('Cookies after wait:', cookies2.cookies ? cookies2.cookies.length : 0);
  for (const c of (cookies2.cookies || [])) {
    console.log(`  ${c.name}=${c.value.slice(0,30)}...`);
  }

  // Step 2: Navigate to authorize URL WITH token
  const authUrl = 'https://auth.ankama.com/login/ankama-guest?' + new URLSearchParams({
    client_id: '18',
    code_challenge: challenge,
    code_challenge_method: 'S256',
    redirect_uri: redirectUri,
    origin_tracker: 'https://www.dofus-touch.com/',
    token: guestToken,
  });
  console.log('\nStep 2: Navigating to authorize URL (with token)...');
  await cdp.send('Page.navigate', { url: authUrl });
  await new Promise(r => setTimeout(r, 5000));

  // Check for code
  const info = await cdp.eval(`
    (() => ({
      url: window.location.href,
      hasCode: window.location.href.includes('code='),
      hasDofusTouch: window.location.href.includes('dofustouch://'),
      bodyText: document.body.innerText ? document.body.innerText.slice(0,200) : '',
      cookies: document.cookie ? document.cookie.slice(0,200) : '',
    }))()
  `, true, false);
  console.log('Final state:', JSON.stringify(info));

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

  console.log('Failed - no code obtained');
  process.exit(1);
}

main().catch(e => { console.error('Fatal:', e.message); process.exit(1); });
