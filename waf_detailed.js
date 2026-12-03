// Detailed WAF challenge monitoring - capture ALL network activity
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
    console.log('Usage: node waf_detailed.js <CDP_PAGE_URL>');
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

  // Monitor all network events for 30 seconds
  console.log('\n=== Monitoring network for 30 seconds ===');
  const start = Date.now();
  const seenUrls = new Set();
  
  while (Date.now() - start < 30000) {
    await new Promise(r => setTimeout(r, 1000));
    
    const events = cdp.getEvents();
    let newEvents = false;
    for (const e of events) {
      if (e.method === 'Network.responseReceived') {
        const resp = e.params.response || {};
        const url = resp.url || '';
        if (!seenUrls.has(url) && url.includes('auth.ankama.com')) {
          seenUrls.add(url);
          newEvents = true;
          console.log(`[${Math.floor((Date.now()-start)/1000)}s] ${resp.status} ${url.slice(0,140)}`);
          if (resp.headers) {
            const wafAction = resp.headers['x-amzn-waf-action'];
            const setCookie = resp.headers['set-cookie'];
            const server = resp.headers['server'];
            if (wafAction) console.log(`    x-amzn-waf-action: ${wafAction}`);
            if (setCookie) console.log(`    set-cookie: ${String(setCookie).slice(0,150)}`);
            if (server) console.log(`    server: ${server}`);
          }
        }
      }
      if (e.method === 'Network.requestWillBeSent') {
        const req = e.params.request || {};
        const url = req.url || '';
        if (!seenUrls.has(url) && url.includes('auth.ankama.com')) {
          seenUrls.add(url);
          newEvents = true;
          console.log(`[${Math.floor((Date.now()-start)/1000)}s] REQUEST ${req.method} ${url.slice(0,140)}`);
        }
      }
    }

    // Check for code in URL
    const loc = await cdp.eval('window.location.href', true, false);
    if (loc.includes('code=')) {
      const m = loc.match(/[?&]code=([^&]+)/);
      if (m) {
        console.log('\nSUCCESS! Code:', decodeURIComponent(m[1]));
        console.log('Verifier:', verifier);
        process.exit(0);
      }
    }
    if (loc.includes('dofustouch://')) {
      const m = loc.match(/code=([^&]+)/);
      if (m) {
        console.log('\nSUCCESS! Code from deep link:', decodeURIComponent(m[1]));
        console.log('Verifier:', verifier);
        process.exit(0);
      }
    }
  }

  console.log('\nNo redirect after 30 seconds. Checking page state...');
  const final = await cdp.eval(`
    (() => ({
      url: window.location.href,
      bodyText: document.body.innerText ? document.body.innerText.slice(0,500) : '',
      cookies: document.cookie ? document.cookie : '',
      scripts: Array.from(document.querySelectorAll('script[src]')).map(s => s.src),
    }))()
  `, true, false);
  console.log('Final URL:', final.url);
  console.log('Final body:', final.bodyText.slice(0,300));
  console.log('Final cookies:', final.cookies);
  console.log('Scripts:', final.scripts);

  process.exit(1);
}

main().catch(e => { console.error('Fatal:', e.message); process.exit(1); });
