#!/usr/bin/env node
// Complete OAuth flow via CDP: create guest token, PKCE, navigate to authorize, capture code.
const { CDP, cdpFindPageTarget } = require('./harness.js');
const crypto = require('crypto');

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

  // Create fresh guest token from page context (shares cookies/session)
  const createData = await cdp.eval(`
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
      }).then(r => r.json()).then(d => ({ok: true, token: d.token}))
        .catch(e => ({ok: false, error: String(e)}));
    })()
  `, true, true);
  console.log('Create guest:', JSON.stringify(createData));

  if (!createData.ok) {
    console.log('Failed to create guest token');
    process.exit(1);
  }

  const guestToken = createData.token;
  console.log('Guest token:', guestToken.slice(0, 30) + '...');

  // PKCE
  const verifier = crypto.randomBytes(64).toString('base64url');
  const challenge = crypto.createHash('sha256').update(verifier).digest('base64url');

  // Build authorize URL with browserLink redirect_uri from Config.webAuth
  const redirectUri = 'https://dt-proxy-production-login.ankama-games.com/authorized';
  const authUrl = 'https://auth.ankama.com/login/ankama-guest?' + new URLSearchParams({
    client_id: '18',
    code_challenge: challenge,
    code_challenge_method: 'S256',
    redirect_uri: redirectUri,
    origin_tracker: 'https://www.dofus-touch.com/',
    token: guestToken,
  });

  console.log('Authorize URL:', authUrl.slice(0, 120) + '...');

  // Clear previous events
  cdp.clearEvents();

  // Navigate to authorize URL
  await cdp.send('Page.navigate', { url: authUrl });

  // Watch for redirects and responses
  for (let i = 0; i < 30; i++) {
    await new Promise(r => setTimeout(r, 1000));
    const loc = await cdp.eval('window.location.href', true, false);
    console.log(i + ':', loc.slice(0, 150));

    if (loc.includes('code=')) {
      console.log('FOUND code in URL:', loc);
      // Extract code
      const m = loc.match(/[?&]code=([^&]+)/);
      if (m) {
        console.log('CODE:', m[1]);
        console.log('VERIFIER:', verifier);
      }
      break;
    }

    if (loc.includes('error') || loc.includes('denied')) {
      console.log('ERROR in URL');
      break;
    }

    // Check for error page
    const bodyText = await cdp.eval('document.body.innerText', true, false);
    if (bodyText && bodyText.includes('ERROR')) {
      console.log('ERROR PAGE:', bodyText.slice(0, 300));
      break;
    }

    // Check for WAF challenge
    const hasWaf = await cdp.eval('document.body.innerText.includes("challenge") || document.body.innerText.includes("goku") || document.body.innerText.includes("WAF")', true, false);
    if (hasWaf) {
      console.log('WAF CHALLENGE DETECTED');
      break;
    }
  }

  // Also check HTTP responses for the authorize redirect
  const respEvents = cdp.getEvents('Network.responseReceived');
  for (const e of respEvents) {
    const params = e.params || {};
    const resp = params.response || {};
    if (resp.status >= 300 && resp.status < 400 && resp.headers && resp.headers.location) {
      console.log('REDIRECT:', resp.status, resp.headers.location);
    }
    if (resp.url.includes('auth.ankama.com')) {
      console.log('RESP:', resp.status, resp.url.slice(0, 100));
    }
  }

  process.exit(0);
}

main().catch(e => { console.error('Fatal:', e.message); process.exit(1); });
