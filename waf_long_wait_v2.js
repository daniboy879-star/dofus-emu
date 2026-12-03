// Wait much longer for WAF challenge to auto-solve - create guest token via Node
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
    console.log('Usage: node waf_long_wait_v2.js <CDP_PAGE_URL>');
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

  // Create guest token via Node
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

  console.log('Navigating to authorize URL...');
  cdp.clearEvents();
  await cdp.send('Page.navigate', { url: authUrl });
  await new Promise(r => setTimeout(r, 5000));

  const start = Date.now();
  while (Date.now() - start < 120000) {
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

  console.log('Timeout after 120 seconds');
  process.exit(1);
}

main().catch(e => { console.error('Fatal:', e.message); process.exit(1); });
