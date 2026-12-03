// Dynamic Auth Manager v3
// Key insight from Windows OAuthLoginForm.cs:
// 1. Persistent cookie profile (NOT fresh each time) — cookies persist across navigations
// 2. Visit login page FIRST to establish session, THEN navigate to authorize
// 3. Desktop UA for auth URLs (not mobile UA — avoids Google disallowed_useragent)
// 4. WAF challenge handling: 202 + x-amzn-waf-action, retry up to 5x with 4.5s delay
// 5. CONTINUE button auto-click on login-authorized pages
// 6. dofustouch://authorized deep link interception
// 7. Host-side token exchange as fallback

const { CDP } = require('./harness.js');
const https = require('https');
const crypto = require('crypto');
const querystring = require('querystring');

function httpPost(url, data, extraHeaders = {}) {
  return new Promise((resolve, reject) => {
    const body = querystring.stringify(data);
    const headers = {
      'Content-Type': 'application/x-www-form-urlencoded',
      'Content-Length': Buffer.byteLength(body),
      'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36',
      'Origin': 'https://www.dofus-touch.com',
      'Referer': 'https://www.dofus-touch.com/',
      'X-Requested-With': 'com.ankama.dofustouch',
      ...extraHeaders
    };
    const req = https.request(url, { method: 'POST', headers }, (res) => {
      let body = '';
      res.on('data', chunk => body += chunk);
      res.on('end', () => resolve({ status: res.statusCode, body, headers: res.headers }));
    });
    req.on('error', reject);
    req.write(body);
    req.end();
  });
}

class DynamicAuthManager {
  constructor(cdpUrl, options = {}) {
    this.cdpUrl = cdpUrl;
    this.cdp = null;
    this.authCode = null;
    this.accessToken = null;
    this.refreshToken = null;
    this.guestCredentials = null;
    this.guestToken = null;
    this.pkceVerifier = null;
    this.pkceChallenge = null;
    this.redirectUri = options.redirectUri || 'https://dt-proxy-production-login.ankama-games.com/authorized';
    this.wafAttempts = 0;
    this.maxWafAttempts = options.maxWafAttempts || 5;
    this.wafGaveUp = false;
    this.deepLinkDispatched = false;
  }

  async connect() {
    this.cdp = new CDP(this.cdpUrl);
    await this.cdp.connect();
    await this.cdp.enableDomains();
    console.log('[Auth] CDP connected');

    // Monitor network events
    setInterval(() => {
      const events = this.cdp.getEvents();
      for (const e of events) {
        if (e.method === 'Network.responseReceived') {
          const resp = e.params.response || {};
          const url = resp.url || '';
          if (url.includes('auth.ankama.com')) {
            console.log(`[Auth NET] ${resp.status} ${url.slice(0,130)}`);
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

  // Step 1: Visit Ankama login page FIRST to establish session cookies
  async establishSession() {
    console.log('[Auth] Step 1: Establishing session on auth.ankama.com/login...');
    this.cdp.clearEvents();
    await this.cdp.send('Page.navigate', { url: 'https://auth.ankama.com/login' });
    await new Promise(r => setTimeout(r, 5000));

    const loc = await this.cdp.eval('window.location.href', true, false);
    console.log(`[Auth] After login nav: ${loc.slice(0,150)}`);

    // Get cookies
    const cookies = await this.cdp.send('Network.getCookies', { urls: ['https://auth.ankama.com/'] });
    console.log(`[Auth] Cookies on auth.ankama.com: ${cookies.cookies ? cookies.cookies.length : 0}`);
    for (const c of (cookies.cookies || [])) {
      console.log(`[Auth]   Cookie: ${c.name}=${c.value.slice(0,20)}... domain=${c.domain} path=${c.path}`);
    }
  }

  // Step 2: Create guest token
  async createGuestToken() {
    console.log('[Auth] Step 2: Creating guest token...');
    const resp = await httpPost('https://auth.ankama.com/token/create-guest', { client_id: '18' });
    if (resp.status !== 200) {
      throw new Error(`Guest token creation failed: ${resp.status} ${resp.body.slice(0,200)}`);
    }
    this.guestToken = JSON.parse(resp.body).token;
    console.log(`[Auth] Guest token: ${this.guestToken.slice(0,30)}...`);
    return this.guestToken;
  }

  // Step 3: Generate PKCE
  generatePKCE() {
    this.pkceVerifier = crypto.randomBytes(64).toString('base64url');
    this.pkceChallenge = crypto.createHash('sha256').update(this.pkceVerifier).digest('base64url');
    console.log('[Auth] Step 3: PKCE generated');
  }

  // Step 4: Build authorize URL
  buildAuthorizeUrl() {
    const url = 'https://auth.ankama.com/login/ankama-guest?' + new URLSearchParams({
      client_id: '18',
      code_challenge: this.pkceChallenge,
      code_challenge_method: 'S256',
      redirect_uri: this.redirectUri,
      origin_tracker: 'https://www.dofus-touch.com/',
      token: this.guestToken,
    });
    console.log(`[Auth] Step 4: Authorize URL built`);
    return url;
  }

  // Step 5: Navigate to authorize URL and handle WAF/challenges
  async navigateAndHandle(maxWaitMs = 30000) {
    const authUrl = this.buildAuthorizeUrl();
    console.log(`[Auth] Step 5: Navigating to authorize URL...`);
    this.cdp.clearEvents();
    await this.cdp.send('Page.navigate', { url: authUrl });
    await new Promise(r => setTimeout(r, 5000));

    const start = Date.now();
    while (Date.now() - start < maxWaitMs) {
      await new Promise(r => setTimeout(r, 1000));

      const info = await this.cdp.eval(`
        (() => {
          const text = document.body.innerText || '';
          const html = document.documentElement.innerHTML || '';
          return {
            url: window.location.href,
            title: document.title,
            hasError: text.includes('ERROR') || text.includes('error'),
            hasChallenge: text.includes('challenge') || text.includes('goku') || text.includes('WAF') || html.includes('gokuProps'),
            hasContinue: text.toLowerCase().includes('continue') || text.toLowerCase().includes('suivant') || text.toLowerCase().includes('accepter') || text.toLowerCase().includes('valider'),
            hasCode: window.location.href.includes('code='),
            hasDofusTouch: window.location.href.includes('dofustouch://'),
            bodySample: text.slice(0,300),
          };
        })()
      `, true, false);

      console.log(`[Auth] State: code=${info.hasCode} continue=${info.hasContinue} challenge=${info.hasChallenge} error=${info.hasError} url=${info.url.slice(0,100)}`);

      // Success: code in URL
      if (info.hasCode) {
        const m = info.url.match(/[?&]code=([^&]+)/);
        if (m) {
          this.authCode = decodeURIComponent(m[1]);
          console.log(`[Auth] SUCCESS! Code: ${this.authCode.slice(0,30)}...`);
          return { success: true, code: this.authCode };
        }
      }

      // Deep link intercepted
      if (info.hasDofusTouch) {
        const m = info.url.match(/code=([^&]+)/);
        if (m) {
          this.authCode = decodeURIComponent(m[1]);
          console.log(`[Auth] SUCCESS! Code from deep link: ${this.authCode.slice(0,30)}...`);
          return { success: true, code: this.authCode };
        }
      }

      // Click CONTINUE button if present
      if (info.hasContinue) {
        console.log('[Auth] Clicking CONTINUE button...');
        const clickResult = await this.cdp.eval(`
          (() => {
            const buttons = Array.from(document.querySelectorAll('button, a, input[type=button], input[type=submit], [role="button"]'));
            for (const btn of buttons) {
              const text = String(btn.textContent || btn.value || '').trim().toLowerCase();
              if (!text || text.length > 120) continue;
              if (/continue/i.test(text)) {
                try { btn.click(); return 'clicked continue: ' + btn.tagName + ' "' + text + '"'; } catch(e) { return 'click failed: ' + String(e); }
              }
            }
            return 'no continue button found';
          })()
        `, true, false);
        console.log(`[Auth] ${clickResult}`);
        await new Promise(r => setTimeout(r, 3000));
        continue;
      }

      // WAF challenge or error — re-navigate after delay
      if (info.hasChallenge || (info.hasError && !info.hasCode)) {
        this.wafAttempts++;
        console.log(`[Auth WAF] Challenge attempt ${this.wafAttempts}/${this.maxWafAttempts}`);

        if (this.wafAttempts > this.maxWafAttempts) {
          console.log('[Auth WAF] Gave up after max attempts');
          this.wafGaveUp = true;
          return { success: false, reason: 'waf_gave_up' };
        }

        console.log(`[Auth WAF] Re-navigating after 4500ms delay...`);
        await new Promise(r => setTimeout(r, 4500));
        if (this.deepLinkDispatched) return { success: false, reason: 'deep_link_dispatched' };
        try {
          await this.cdp.send('Page.navigate', { url: authUrl });
          await new Promise(r => setTimeout(r, 3000));
        } catch(e) {
          console.log(`[Auth WAF] Re-navigate error: ${e.message}`);
        }
        continue;
      }

      // No error/challenge — check again
      if (!info.hasError && !info.hasChallenge && !info.hasContinue) {
        const loc = await this.cdp.eval('window.location.href', true, false);
        if (loc.includes('code=')) {
          const m = loc.match(/[?&]code=([^&]+)/);
          if (m) {
            this.authCode = decodeURIComponent(m[1]);
            console.log(`[Auth] SUCCESS! Code: ${this.authCode.slice(0,30)}...`);
            return { success: true, code: this.authCode };
          }
        }
        return { success: false, reason: 'page_loaded_no_code' };
      }
    }

    return { success: false, reason: 'timeout' };
  }

  // Step 6: Exchange code for access token (host-side fallback)
  async exchangeCodeForToken() {
    if (!this.authCode) throw new Error('No auth code to exchange');
    if (!this.pkceVerifier) throw new Error('No PKCE verifier');

    console.log('[Auth] Step 6: Exchanging code for access token...');

    // Get cookies from browser for replay
    const cookies = await this.cdp.send('Network.getCookies', { urls: ['https://auth.ankama.com/'] });
    let cookieHeader = '';
    if (cookies && cookies.cookies) {
      cookieHeader = cookies.cookies.map(c => `${c.name}=${c.value}`).join('; ');
    }
    console.log(`[Auth] Cookie header for exchange: ${cookieHeader.slice(0,100)}...`);

    const body = `grant_type=authorization_code&client_id=18&code=${encodeURIComponent(this.authCode)}&code_verifier=${encodeURIComponent(this.pkceVerifier)}&redirect_uri=${encodeURIComponent(this.redirectUri)}`;

    const uaVariants = [
      { ua: 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36', origin: 'https://dofus.local', cookies: cookieHeader, label: 'desktop+cookies' },
      { ua: 'Mozilla/5.0 (Linux; Android 10; SM-A515F Build/QP1A.190711.020) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Mobile Safari/537.36', origin: 'https://dofus.local', cookies: cookieHeader, label: 'mobile+cookies' },
      { ua: 'Mozilla/5.0 (Linux; Android 10; SM-A515F Build/QP1A.190711.020) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Mobile Safari/537.36', origin: '', cookies: '', label: 'mobile-no-cookie' },
    ];

    for (const variant of uaVariants) {
      console.log(`[Auth] Exchange attempt: ${variant.label}...`);
      try {
        const resp = await httpPost('https://auth.ankama.com/token', {
          grant_type: 'authorization_code',
          client_id: '18',
          code: this.authCode,
          code_verifier: this.pkceVerifier,
          redirect_uri: this.redirectUri,
        }, {
          'User-Agent': variant.ua,
          'Origin': variant.origin,
          'Referer': variant.origin + '/',
          ...(variant.cookies ? { 'Cookie': variant.cookies } : {})
        });
        console.log(`[Auth] Exchange ${variant.label}: ${resp.status}`);
        if (resp.status === 200) {
          const tokenData = JSON.parse(resp.body);
          this.accessToken = tokenData.access_token;
          this.refreshToken = tokenData.refresh_token;
          this.guestCredentials = tokenData.guest_credentials;
          console.log(`[Auth] SUCCESS! access_len=${this.accessToken ? this.accessToken.length : 0} refresh_len=${this.refreshToken ? this.refreshToken.length : 0} guest_creds=${this.guestCredentials ? 'yes' : 'no'}`);

          const fs = require('fs');
          fs.writeFileSync('auth/guest_token.json', JSON.stringify(tokenData, null, 2) + '\n');
          console.log('[Auth] Saved to auth/guest_token.json');
          return tokenData;
        }
      } catch(e) {
        console.log(`[Auth] Exchange ${variant.label} error: ${e.message}`);
      }
    }

    throw new Error('Token exchange failed on all variants');
  }

  // Step 7: Inject code back into game via deep link
  async injectCodeIntoGame() {
    if (!this.authCode) throw new Error('No auth code to inject');

    console.log('[Auth] Step 7: Injecting code into game...');

    const deepLinkUrl = `dofustouch://authorized?code=${encodeURIComponent(this.authCode)}`;

    const result = await this.cdp.eval(`
      (() => {
        var result = 'No handler found';
        if (window.IonicDeeplink && typeof window.IonicDeeplink.fire === 'function') {
          window.IonicDeeplink.fire({ url: '${deepLinkUrl}' });
          result = 'Injected via IonicDeeplink.fire';
        }
        if (window.__onDeepLinkCallback) {
          window.__onDeepLinkCallback('${deepLinkUrl}');
          result = 'Injected via __onDeepLinkCallback';
        }
        if (window.webauth_exchange) {
          window.webauth_exchange('${this.authCode}');
          result = 'Injected via webauth_exchange';
        }
        return result;
      })()
    `, true, false);
    console.log(`[Auth] ${result}`);

    await this.cdp.eval(`
      (() => {
        if (window.chrome && window.chrome.webview && window.chrome.webview.postMessage) {
          window.chrome.webview.postMessage(JSON.stringify({ type: 'webauth_exchange', code: '${this.authCode}' }));
          return 'Posted via webview';
        }
        return '';
      })()
    `, true, false);

    return result;
  }

  // Run the full flow
  async runFullFlow() {
    console.log('=== DYNAMIC AUTH FLOW v3 — Session-First Approach ===\n');

    await this.connect();
    await this.waitForLoad();

    // Step 1: Establish session first
    await this.establishSession();

    // Step 2-3: Create guest token + PKCE
    await this.createGuestToken();
    this.generatePKCE();

    // Step 4-5: Navigate and handle
    const result = await this.navigateAndHandle(30000);

    if (result.success) {
      await this.exchangeCodeForToken();
      await this.injectCodeIntoGame();
      console.log('\n=== AUTH FLOW COMPLETE ===');
      return true;
    }

    console.log(`\n=== AUTH FLOW FAILED: ${result.reason} ==='`);
    return false;
  }
}

module.exports = { DynamicAuthManager };

if (require.main === module) {
  const cdpUrl = process.argv[2] || null;
  if (!cdpUrl) {
    console.log('Usage: node dynamic_auth_v3.js <CDP_PAGE_URL>');
    process.exit(1);
  }

  const mgr = new DynamicAuthManager(cdpUrl);
  mgr.runFullFlow().then(success => {
    if (success) {
      console.log('\n[AUTH] Dynamic auth flow v3 completed successfully!');
    } else {
      console.log('\n[AUTH] Dynamic auth flow v3 failed.');
      process.exit(1);
    }
  }).catch(e => {
    console.error('[Auth] Fatal error:', e.message);
    process.exit(1);
  });
}
