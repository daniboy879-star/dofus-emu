// After challenge page sets cookies, try direct HTTP request to authorize
const { CDP } = require('./harness.js');
const https = require('https');
const crypto = require('crypto');
const querystring = require('querystring');

function httpGet(url, cookieHeader) {
  return new Promise((resolve, reject) => {
    const headers = {
      'User-Agent': 'Mozilla/5.0 (Linux; Android 10; SM-A515F Build/QP1A.190711.020) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/112.0.5615.137 Mobile Safari/537.36',
      'Origin': 'https://www.dofus-touch.com',
      'Referer': 'https://www.dofus-touch.com/',
      'X-Requested-With': 'com.ankama.dofustouch'
    };
    if (cookieHeader) headers['Cookie'] = cookieHeader;
    const req = https.get(url, { headers }, (res) => {
      let body = '';
      res.on('data', chunk => body += chunk);
      res.on('end', () => resolve({ status: res.statusCode, body, headers: res.headers }));
    });
    req.on('error', reject);
  });
}

async function main() {
  const cdpUrl = process.argv[2] || null;
  if (!cdpUrl) {
    console.log('Usage: node waf_cookie_exchange.js <CDP_PAGE_URL>');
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

  const verifier = crypto.randomBytes(64).toString('base64url');
  const challenge = crypto.createHash('sha256').update(verifier).digest('base64url');
  const redirectUri = 'https://dt-proxy-production-login.ankama-games.com/authorized';

  const authUrl = 'https://auth.ankama.com/login/ankama-guest?' + new URLSearchParams({
    client_id: '18',
    code_challenge: challenge,
    code_challenge_method: 'S256',
    redirect_uri: redirectUri,
    origin_tracker: 'https://www.dofus-touch.com/',
    token: guestToken,
  });

  // Step 1: Navigate to challenge page to get WAF cookie
  console.log('Step 1: Loading challenge page...');
  cdp.clearEvents();
  await cdp.send('Page.navigate', { url: authUrl });
  await new Promise(r => setTimeout(r, 8000));

  // Get cookies from browser
  const cookies = await cdp.send('Network.getCookies', { urls: ['https://auth.ankama.com/'] });
  const cookieHeader = cookies.cookies ? cookies.cookies.map(c => `${c.name}=${c.value}`).join('; ') : '';
  console.log('Cookies from browser:', cookieHeader.slice(0,100) + '...');

  // Step 2: Make direct HTTP request to authorize with challenge cookies
  console.log('\nStep 2: Direct HTTP request to authorize with WAF cookies...');
  const resp = await httpGet(authUrl, cookieHeader);
  console.log(`Status: ${resp.status}`);
  console.log(`Body: ${resp.body.slice(0,300)}`);
  
  if (resp.status === 200) {
    // Check if we got a redirect or the actual page
    if (resp.body.includes('code=')) {
      const m = resp.body.match(/code=([^&]+)/);
      if (m) {
        console.log('SUCCESS! Code found in body:', decodeURIComponent(m[1]));
        console.log('Verifier:', verifier);
        process.exit(0);
      }
    }
    // Check for redirect
    if (resp.headers.location) {
      console.log('Redirect to:', resp.headers.location);
      const m = resp.headers.location.match(/code=([^&]+)/);
      if (m) {
        console.log('SUCCESS! Code in redirect:', decodeURIComponent(m[1]));
        console.log('Verifier:', verifier);
        process.exit(0);
      }
    }
    console.log('Got 200 but no code found');
  } else if (resp.status === 302 || resp.status === 301) {
    console.log('Redirect to:', resp.headers.location);
    const m = resp.headers.location.match(/code=([^&]+)/);
    if (m) {
      console.log('SUCCESS! Code in redirect:', decodeURIComponent(m[1]));
      console.log('Verifier:', verifier);
      process.exit(0);
    }
  } else if (resp.status === 403) {
    console.log('Still 403 - WAF challenge not solved yet');
  }

  console.log('Failed');
  process.exit(1);
}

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

main().catch(e => { console.error('Fatal:', e.message); process.exit(1); });
