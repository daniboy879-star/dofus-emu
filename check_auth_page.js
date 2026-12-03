// Examine the auth page after navigation to understand WAF challenge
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
    console.log('Usage: node check_auth_page.js <CDP_PAGE_URL>');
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
  const createResp = await httpPost('https://auth.ankama.com/token/create-guest', { client_id: '18' });
  if (createResp.status !== 200) {
    console.log('Failed to create guest token:', createResp.body.slice(0,200));
    process.exit(1);
  }
  const guestToken = JSON.parse(createResp.body).token;
  console.log('Guest token:', guestToken.slice(0,30) + '...');

  // PKCE
  const verifier = crypto.randomBytes(64).toString('base64url');
  const challenge = crypto.createHash('sha256').update(verifier).digest('base64url');

  // Build authorize URL
  const redirectUri = 'https://dt-proxy-production-login.ankama-games.com/authorized';
  const authUrl = 'https://auth.ankama.com/login/ankama-guest?' + new URLSearchParams({
    client_id: '18',
    code_challenge: challenge,
    code_challenge_method: 'S256',
    redirect_uri: redirectUri,
    origin_tracker: 'https://www.dofus-touch.com/',
    token: guestToken,
  });
  console.log('Navigate URL:', authUrl);

  cdp.clearEvents();
  await cdp.send('Page.navigate', { url: authUrl });
  await new Promise(r => setTimeout(r, 5000));

  // Examine the page
  const pageInfo = await cdp.eval(`
    (() => ({
      url: window.location.href,
      title: document.title,
      bodyText: document.body.innerText ? document.body.innerText.slice(0,1000) : '',
      html: document.documentElement.innerHTML ? document.documentElement.innerHTML.slice(0,2000) : '',
      hasGokuProps: typeof window.gokuProps !== 'undefined',
      hasAwsWafCookieDomainList: typeof window.awsWafCookieDomainList !== 'undefined',
      forms: Array.from(document.forms).map(f => ({action: f.action, method: f.method})),
      buttons: Array.from(document.querySelectorAll('button, a, input[type=button], input[type=submit]')).map(b => ({
        tag: b.tagName,
        text: (b.innerText || b.textContent || b.value || '').trim().slice(0,80),
        href: b.href || ''
      })).slice(0,20),
      cookies: document.cookie ? document.cookie.slice(0,500) : ''
    }))()
  `, true, false);
  console.log('\n=== PAGE INFO ===');
  console.log(JSON.stringify(pageInfo, null, 2));

  // Get network events
  const respEvents = cdp.getEvents('Network.responseReceived');
  console.log('\n=== NETWORK EVENTS (auth.ankama.com) ===');
  for (const e of respEvents) {
    const resp = e.params.response || {};
    const url = resp.url || '';
    if (url.includes('auth.ankama.com')) {
      console.log(`${resp.status} ${url.slice(0,140)}`);
      if (resp.headers && resp.headers['x-amzn-waf-action']) {
        console.log(`   x-amzn-waf-action: ${resp.headers['x-amzn-waf-action']}`);
      }
      if (resp.headers && resp.headers['set-cookie']) {
        console.log(`   set-cookie: ${String(resp.headers['set-cookie']).slice(0,200)}`);
      }
    }
  }

  // Get cookies
  const cookies = await cdp.send('Network.getCookies', { urls: ['https://auth.ankama.com/'] });
  console.log('\n=== COOKIES ===');
  for (const c of (cookies.cookies || [])) {
    console.log(`${c.name}=${c.value.slice(0,30)}... domain=${c.domain} path=${c.path} secure=${c.secure} httpOnly=${c.httpOnly} sameSite=${c.sameSite}`);
  }

  process.exit(0);
}

main().catch(e => { console.error('Fatal:', e.message); process.exit(1); });
