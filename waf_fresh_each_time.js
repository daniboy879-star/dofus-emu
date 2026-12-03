// Fresh token + PKCE for each WAF attempt, with extended wait for challenge.js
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
    console.log('Usage: node waf_fresh_each_time.js <CDP_PAGE_URL>');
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

  for (let attempt = 0; attempt < 5; attempt++) {
    console.log(`\n=== WAF Attempt ${attempt + 1}/5 ===`);

    // Create fresh guest token for each attempt
    const createResp = await httpPost('https://auth.ankama.com/token/create-guest', { client_id: '18' });
    if (createResp.status !== 200) {
      console.log('Failed to create guest token:', createResp.body.slice(0,200));
      continue;
    }
    const guestToken = JSON.parse(createResp.body).token;
    console.log('Guest token:', guestToken.slice(0,30) + '...');

    // Fresh PKCE for each attempt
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

    // Check initial page state
    const info1 = await cdp.eval(`
      (() => ({
        url: window.location.href,
        bodyText: document.body.innerText ? document.body.innerText.slice(0,200) : '',
        cookies: document.cookie ? document.cookie : '',
      }))()
    `, true, false);
    console.log(`Initial: ${info1.url.slice(0,100)}`);
    console.log(`Cookies: ${info1.cookies ? info1.cookies.slice(0,80) : 'none'}`);
    console.log(`Body: ${info1.bodyText.slice(0,150)}`);

    // Wait for challenge.js to execute (could take time)
    console.log('Waiting 15s for challenge.js to execute...');
    await new Promise(r => setTimeout(r, 15000));

    // Check again - cookies might have changed, page might have redirected
    const info2 = await cdp.eval(`
      (() => ({
        url: window.location.href,
        bodyText: document.body.innerText ? document.body.innerText.slice(0,200) : '',
        cookies: document.cookie ? document.cookie : '',
        hasCode: window.location.href.includes('code='),
        hasDofusTouch: window.location.href.includes('dofustouch://'),
      }))()
    `, true, false);
    console.log(`After 15s: ${info2.url.slice(0,100)}`);
    console.log(`Cookies: ${info2.cookies ? info2.cookies.slice(0,80) : 'none'}`);
    console.log(`Body: ${info2.bodyText.slice(0,150)}`);

    if (info2.hasCode) {
      const m = info2.url.match(/[?&]code=([^&]+)/);
      if (m) {
        console.log('\nSUCCESS! Code:', decodeURIComponent(m[1]));
        console.log('Verifier:', verifier);
        process.exit(0);
      }
    }

    if (info2.hasDofusTouch) {
      const m = info2.url.match(/code=([^&]+)/);
      if (m) {
        console.log('\nSUCCESS! Code from deep link:', decodeURIComponent(m[1]));
        console.log('Verifier:', verifier);
        process.exit(0);
      }
    }

    // If still on error page, maybe challenge.js set cookies but we need to re-navigate
    // Try re-navigating to the same URL - cookies should now be set
    console.log('Re-navigating to same URL with cookies set...');
    await cdp.send('Page.navigate', { url: authUrl });
    await new Promise(r => setTimeout(r, 5000));

    const info3 = await cdp.eval(`
      (() => ({
        url: window.location.href,
        bodyText: document.body.innerText ? document.body.innerText.slice(0,200) : '',
        cookies: document.cookie ? document.cookie : '',
        hasCode: window.location.href.includes('code='),
        hasDofusTouch: window.location.href.includes('dofustouch://'),
      }))()
    `, true, false);
    console.log(`After re-nav: ${info3.url.slice(0,100)}`);
    console.log(`Cookies: ${info3.cookies ? info3.cookies.slice(0,80) : 'none'}`);
    console.log(`Body: ${info3.bodyText.slice(0,150)}`);

    if (info3.hasCode) {
      const m = info3.url.match(/[?&]code=([^&]+)/);
      if (m) {
        console.log('\nSUCCESS! Code:', decodeURIComponent(m[1]));
        console.log('Verifier:', verifier);
        process.exit(0);
      }
    }

    if (info3.hasDofusTouch) {
      const m = info3.url.match(/code=([^&]+)/);
      if (m) {
        console.log('\nSUCCESS! Code from deep link:', decodeURIComponent(m[1]));
        console.log('Verifier:', verifier);
        process.exit(0);
      }
    }

    console.log('Attempt failed, trying next...\n');
  }

  console.log('Failed after all attempts');
  process.exit(1);
}

main().catch(e => { console.error('Fatal:', e.message); process.exit(1); });
