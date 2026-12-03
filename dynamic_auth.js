// Dynamic Auth Manager for Dofus Touch guest login
// Lets the game client drive the OAuth flow naturally (like on Android),
// and we assist/manage via CDP: observe, help with WAF challenges,
// click continue buttons, capture codes, inject via deep link.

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
      let body = '';
      res.on('data', chunk => body += chunk);
      res.on('end', () => resolve({ status: res.statusCode, body: body, headers: res.headers }));
    });
    req.on('error', reject);
    req.write(body);
    req.end();
  });
}

class DynamicAuthManager {
  constructor(cdpUrl) {
    this.cdpUrl = cdpUrl;
    this.cdp = null;
    this.guestToken = null;
    this.pkceVerifier = null;
    this.pkceChallenge = null;
    this.authCode = null;
    this.accessToken = null;
    this.redirectUri = 'https://dt-proxy-production-login.ankama-games.com/authorized';
    this.events = [];
  }

  async connect() {
    this.cdp = new CDP(this.cdpUrl);
    await this.cdp.connect();
    await this.cdp.enableDomains();
    console.log('[Auth] CDP connected');

    // Poll for network events periodically
    setInterval(() => {
      const events = this.cdp.getEvents();
      for (const e of events) {
        if (e.method === 'Network.responseReceived') {
          const resp = e.params.response || {};
          if (resp.url.includes('auth.ankama.com')) {
            console.log(`[Auth] ${resp.status} ${resp.url.slice(0,120)}`);
          }
        }
        if (e.method === 'Network.webSocketFrameReceived') {
          const payload = (e.params.response || {}).payloadData || '';
          if (payload.includes('HelloConnect') || payload.includes('ConnectionFailed') || payload.includes('IdentificationFailed')) {
            console.log(`[Auth WS] <= ${payload.slice(0,200)}`);
          }
        }
        if (e.method === 'Network.webSocketFrameSent') {
          const payload = (e.params.response || {}).payloadData || '';
          if (payload.includes('login') || payload.includes('connecting')) {
            console.log(`[Auth WS] => ${payload.slice(0,200)}`);
          }
        }
      }
    }, 1000).unref();
  }

  async waitForLoad() {
    for (let i = 0; i < 30; i++) {
      const state = await this.cdp.eval('document.readyState', true, false);
      if (state === 'complete') break;
      await new Promise(r => setTimeout(r, 500));
    }
    console.log('[Auth] Page loaded');
  }

  // Step 1: Create guest token (game does this via requestWebAuthGuestToken)
  async createGuestToken() {
    console.log('[Auth] Creating guest token...');
    const resp = await httpPost('https://auth.ankama.com/token/create-guest', { client_id: '18' });
    if (resp.status !== 200) {
      throw new Error(`Guest token creation failed: ${resp.status} ${resp.body.slice(0,200)}`);
    }
    this.guestToken = JSON.parse(resp.body).token;
    console.log(`[Auth] Guest token: ${this.guestToken.slice(0,30)}...`);
    return this.guestToken;
  }

  // Step 2: Generate PKCE
  generatePKCE() {
    const crypto = require('crypto');
    this.pkceVerifier = crypto.randomBytes(64).toString('base64url');
    this.pkceChallenge = crypto.createHash('sha256').update(this.pkceVerifier).digest('base64url');
    console.log('[Auth] PKCE generated');
  }

  // Step 3: Build authorize URL (game does this via requestWebAuthKey)
  buildAuthorizeUrl() {
    const url = 'https://auth.ankama.com/login/ankama-guest?' + new URLSearchParams({
      client_id: '18',
      code_challenge: this.pkceChallenge,
      code_challenge_method: 'S256',
      redirect_uri: this.redirectUri,
      origin_tracker: 'https://www.dofus-touch.com/',
      token: this.guestToken,
    });
    console.log('[Auth] Authorize URL built');
    return url;
  }

  // Step 4: Navigate browser to authorize URL and handle WAF/continue
  async navigateAndHandleAuth(maxAttempts = 5) {
    for (let attempt = 0; attempt < maxAttempts; attempt++) {
      console.log(`\n[Auth] Attempt ${attempt + 1}/${maxAttempts}: Navigating to authorize URL...`);
      
      this.cdp.clearEvents();
      const authUrl = this.buildAuthorizeUrl();
      await this.cdp.send('Page.navigate', { url: authUrl });
      await new Promise(r => setTimeout(r, 5000));

      const loc = await this.cdp.eval('window.location.href', true, false);
      console.log(`[Auth] URL: ${loc.slice(0,150)}`);

      // Check for success (code in URL)
      if (loc.includes('code=')) {
        const m = loc.match(/[?&]code=([^&]+)/);
        if (m) {
          this.authCode = decodeURIComponent(m[1]);
          console.log(`[Auth] SUCCESS! Code captured: ${this.authCode.slice(0,30)}...`);
          return true;
        }
      }

      // Check for error page
      const pageInfo = await this.cdp.eval(`
        (() => ({
          bodyText: document.body.innerText || '',
          hasError: document.body.innerText ? document.body.innerText.includes('ERROR') : false,
          hasContinue: document.body.innerText ? document.body.innerText.toLowerCase().includes('continue') : false,
          hasChallenge: document.body.innerText ? (document.body.innerText.includes('challenge') || document.body.innerText.includes('goku') || document.body.innerText.includes('WAF')) : false,
          html: document.documentElement.innerHTML,
        }))()
      `, true, false);

      console.log(`[Auth] Page: error=${pageInfo.hasError}, continue=${pageInfo.hasContinue}, challenge=${pageInfo.hasChallenge}`);
      console.log(`[Auth] Body: ${JSON.stringify(pageInfo.bodyText.slice(0,300))}`);

      // If there's a continue button, click it
      if (pageInfo.hasContinue) {
        console.log('[Auth] Looking for continue button...');
        const clicked = await this.cdp.eval(`
          (() => {
            const buttons = Array.from(document.querySelectorAll('button, a, input[type=button], input[type=submit]'));
            for (const btn of buttons) {
              const text = (btn.innerText || btn.textContent || '').toLowerCase();
              if (text.includes('continue') || text.includes('suivant') || text.includes('accepter') || text.includes('accept')) {
                btn.click();
                return 'clicked: ' + (btn.tagName + ' ' + text);
              }
            }
            return 'no continue button found';
          })()
        `, true, false);
        console.log(`[Auth] ${clicked}`);
        await new Promise(r => setTimeout(r, 3000));
        continue;
      }

      // If there's a WAF challenge, try to solve it
      if (pageInfo.hasChallenge || pageInfo.hasError) {
        console.log('[Auth] WAF challenge or error detected, waiting for JS to resolve...');
        await new Promise(r => setTimeout(r, 5000));
        
        // Re-check after wait
        const loc2 = await this.cdp.eval('window.location.href', true, false);
        if (loc2.includes('code=')) {
          const m = loc2.match(/[?&]code=([^&]+)/);
          if (m) {
            this.authCode = decodeURIComponent(m[1]);
            console.log(`[Auth] SUCCESS after wait! Code: ${this.authCode.slice(0,30)}...`);
            return true;
          }
        }
      }

      await new Promise(r => setTimeout(r, 3000));
    }

    console.log('[Auth] Failed to get code after all attempts');
    return false;
  }

  // Step 5: Exchange code for access token (game does this via requestWebAuthToken)
  async exchangeCodeForToken() {
    if (!this.authCode) {
      throw new Error('No auth code to exchange');
    }

    console.log('[Auth] Exchanging code for access token...');
    const resp = await httpPost('https://auth.ankama.com/token', {
      grant_type: 'authorization_code',
      client_id: '18',
      code: this.authCode,
      code_verifier: this.pkceVerifier,
      redirect_uri: this.redirectUri,
    });

    if (resp.status !== 200) {
      throw new Error(`Token exchange failed: ${resp.status} ${resp.body.slice(0,500)}`);
    }

    const tokenData = JSON.parse(resp.body);
    this.accessToken = tokenData.access_token;
    console.log(`[Auth] Access token: ${this.accessToken.slice(0,40)}...`);
    console.log(`[Auth] Refresh token: ${tokenData.refresh_token ? tokenData.refresh_token.slice(0,40) + '...' : 'none'}`);
    console.log(`[Auth] Guest credentials: ${tokenData.guest_credentials ? 'yes' : 'no'}`);

    // Save token
    const fs = require('fs');
    fs.writeFileSync('auth/guest_token.json', JSON.stringify(tokenData, null, 2) + '\n');
    console.log('[Auth] Saved to auth/guest_token.json');

    return tokenData;
  }

  // Step 6: Inject the code back into the game via deep link
  async injectCodeIntoGame() {
    if (!this.authCode) {
      throw new Error('No auth code to inject');
    }

    console.log('[Auth] Injecting code into game via deep link...');

    // The game uses IonicDeeplink.fire() to handle deep links
    // The deep link URL format: dofustouch://authorized?code=<code>
    const deepLinkUrl = `dofustouch://authorized?code=${encodeURIComponent(this.authCode)}`;

    const result = await this.cdp.eval(`
      (() => {
        if (window.IonicDeeplink && typeof window.IonicDeeplink.fire === 'function') {
          window.IonicDeeplink.fire({ url: '${deepLinkUrl}' });
          return 'Injected via IonicDeeplink.fire';
        } else if (window.__onDeepLinkCallback) {
          window.__onDeepLinkCallback('${deepLinkUrl}');
          return 'Injected via __onDeepLinkCallback';
        } else {
          return 'No deep link handler found';
        }
      })()
    `, true, false);
    console.log(`[Auth] ${result}`);

    // Also try posting via webview message (as the host would)
    const postResult = await this.cdp.eval(`
      (() => {
        if (window.chrome && window.chrome.webview && window.chrome.webview.postMessage) {
          window.chrome.webview.postMessage(JSON.stringify({ type: 'webauth_exchange', code: '${this.authCode}' }));
          return 'Posted via webview';
        }
        return 'No webview postMessage';
      })()
    `, true, false);
    console.log(`[Auth] ${postResult}`);

    return result;
  }

  // Step 7: Trigger the game's own guest login flow
  async triggerGameGuestLogin() {
    console.log('[Auth] Triggering game guest login flow...');

    // Pre-seed guest credentials like the C# host does
    await this.cdp.eval(`
      (() => {
        var raw = localStorage.getItem('dofus.1');
        var prefs = {};
        if (raw) { try { prefs = JSON.parse(raw); } catch(e) { prefs = {}; } }
        var existing = prefs['all#guestAccount'];
        if (!existing || !existing.login) {
          prefs['all#guestAccount'] = { login: '[GUEST]placeholder', password: 'placeholder' };
          localStorage.setItem('dofus.1', JSON.stringify(prefs));
          return 'Pre-seeded guest credentials';
        }
        return 'Already has guest credentials';
      })()
    `, true, false);

    // Trigger playWithGuest
    const result = await this.cdp.eval(`
      (() => {
        var ls = window.gui.loginScreen;
        if (ls && typeof ls.playWithGuest === 'function') {
          try {
            ls.playWithGuest();
            return 'Called playWithGuest()';
          } catch(e) {
            return 'Error: ' + String(e);
          }
        }
        return 'playWithGuest not available';
      })()
    `, true, false);
    console.log(`[Auth] ${result}`);

    return result;
  }

  // Run the full dynamic auth flow
  async runFullFlow() {
    console.log('=== DYNAMIC AUTH FLOW START ===\n');

    // Connect and wait for load
    await this.connect();
    await this.waitForLoad();

    // Step 1: Create guest token
    await this.createGuestToken();

    // Step 2: Generate PKCE
    this.generatePKCE();

    // Step 3-4: Navigate and handle auth
    const success = await this.navigateAndHandleAuth();
    if (!success) {
      console.log('[Auth] FLOW FAILED: Could not obtain auth code');
      return false;
    }

    // Step 5: Exchange code for token
    await this.exchangeCodeForToken();

    // Step 6: Inject back into game
    await this.injectCodeIntoGame();

    console.log('\n=== DYNAMIC AUTH FLOW COMPLETE ===');
    return true;
  }
}

module.exports = { DynamicAuthManager };

// CLI entry point
if (require.main === module) {
  const cdpUrl = process.argv[2] || null;
  if (!cdpUrl) {
    console.log('Usage: node dynamic_auth.js <CDP_PAGE_URL>');
    process.exit(1);
  }

  const mgr = new DynamicAuthManager(cdpUrl);
  mgr.runFullFlow().then(success => {
    if (success) {
      console.log('\n[AUTH] Dynamic auth flow completed successfully!');
    } else {
      console.log('\n[AUTH] Dynamic auth flow failed.');
      process.exit(1);
    }
  }).catch(e => {
    console.error('[Auth] Fatal error:', e.message);
    process.exit(1);
  });
}
