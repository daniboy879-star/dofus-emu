// OAuth flow with WAF challenge handling
const { CDP } = require('./harness.js');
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

const cdpUrl = process.argv[2] || null;

async function main() {
  if (!cdpUrl) {
    console.log('Usage: node cdp_oauth_waf.js <CDP_PAGE_URL>');
    process.exit(1);
  }

  const cdp = new CDP(cdpUrl);
  await cdp.connect();
  await cdp.enableDomains();

  // Create guest token
  const createResp = await httpPost('https://auth.ankama.com/token/create-guest', { client_id: '18' });
  if (createResp.status !== 200) {
    console.log('Failed to create guest:', createResp.body.slice(0, 200));
    process.exit(1);
  }
  const guestToken = JSON.parse(createResp.body).token;
  console.log('Guest token:', guestToken.slice(0, 30) + '...');

  const crypto = require('crypto');
  const verifier = crypto.randomBytes(64).toString('base64url');
  const challenge = crypto.createHash('sha256').update(verifier).digest('base64url');

  const redirectUri = 'https://dt-proxy-production-login.ankama-games.com/authorized';

  // WAF challenge retry loop (like C# OAuthLoginForm)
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

    cdp.clearEvents();
    await cdp.send('Page.navigate', { url: authUrl });

    // Wait for page to settle
    await new Promise(r => setTimeout(r, 4000));

    const loc = await cdp.eval('window.location.href', true, false);
    console.log('URL:', loc.slice(0, 150));

    // Check for code in URL (success)
    if (loc.includes('code=')) {
      const m = loc.match(/[?&]code=([^&]+)/);
      if (m) {
        console.log('SUCCESS! CODE:', decodeURIComponent(m[1]));
        console.log('VERIFIER:', verifier);
        process.exit(0);
      }
    }

    // Check for WAF challenge
    const wafInfo = await cdp.eval(`
      (() => {
        const text = document.body.innerText || '';
        return {
          hasError: text.includes('ERROR'),
          hasChallenge: text.includes('challenge') || text.includes('goku') || text.includes('WAF'),
          hasContinue: text.toLowerCase().includes('continue'),
          textSample: text.slice(0, 200)
        };
      })()
    `, true, false);
    console.log('WAF info:', JSON.stringify(wafInfo));

    // Check for aws-waf-token cookie
    const cookies = await cdp.send('Network.getCookies', {
      urls: ['https://auth.ankama.com/']
    });
    const wafCookie = cookies.cookies.find(c => c.name.includes('waf') || c.name.includes('token'));
    if (wafCookie) {
      console.log('WAF cookie found:', wafCookie.name, '=', wafCookie.value.slice(0, 20) + '...');
    }

    // Check response statuses
    const respEvents = cdp.getEvents('Network.responseReceived');
    for (const e of respEvents) {
      const params = e.params || {};
      const resp = params.response || {};
      if (resp.url.includes('auth.ankama.com/login/ankama-guest')) {
        console.log('  Auth response:', resp.status, resp.url.slice(0, 80));
      }
    }

    // Wait before retry (C# code waits between retries)
    await new Promise(r => setTimeout(r, 3000));
  }

  console.log('\nWAF challenge not resolved after 5 attempts');
  console.log('VERIFIER (for manual code exchange):', verifier);
  process.exit(0);
}

main().catch(e => { console.error('Fatal:', e.message); process.exit(1); });
