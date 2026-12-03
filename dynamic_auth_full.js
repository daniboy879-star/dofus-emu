// Dynamic Auth Manager — Full Windows-parity implementation
// Replicates the Windows OAuthLoginForm behavior on Linux via CDP:
// - Persistent cookie profile across attempts
// - Desktop UA for OAuth (not mobile UA — avoids Google disallowed_useragent)
// - WAF challenge handling (202 + x-amzn-waf-action, up to 5 retries, 4.5s delay)
// - CONTINUE button auto-click on login-authorized pages
// - dofustouch://authorized deep link interception
// - Auth cookie capture and replay
// - Host-side token exchange as fallback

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
    const req = https.request(url, {
      method: 'POST',
      headers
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

function httpGet(url, extraHeaders = {}) {
  return new Promise((resolve, reject) => {
    const headers = {
      'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36',
      'Origin': 'https://www.dofus-touch.com',
      'Referer': 'https://www.dofus-touch.com/',
      ...extraHeaders
    };
    const req = https.get(url, { headers }, (res) => {
      let body = '';
      res.on('data', chunk => body += chunk);
      res.on('end', () => resolve({ status: res.statusCode, body: body, headers: res.headers }));
    });
    req.on('error', reject);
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
    this.wafLastAt = null;
    this.wafSeen202 = false;
    this.wafUrl = null;
    this.wafGaveUp = false;
    this.cloudFrontBlockLogged = false;
    this.deepLinkDispatched = false;
    this.continueMimicStarted = false;
    this.cookies = {}; // domain -> path -> name -> cookie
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
            if (resp.status === 403) {
              this.reportCloudFrontBlock(url, resp.headers);
            } else if (resp.status === 202 && this.wafActionHeader(resp.headers)) {
              this.wafSeen202 = true;
              if (!this.wafUrl) this.wafUrl = resp.url;
              console.log(`[Auth WAF] 202 challenge on ${this.wafHostOf(resp.url)}`);
            }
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

  wafActionHeader(headers) {
    if (!headers) return null;
    try {
      if (headers.contains && headers.contains('x-amzn-waf-action')) {
        return headers.getHeader('x-amzn-waf-action');
      }
      for (const [k, v] of Object.entries(headers)) {
        if (k.toLowerCase() === 'x-amzn-waf-action') return v;
      }
    } catch(e) {}
    return null;
  }

  wafHostOf(url) {
    if (!url) return '(unknown)';
    const q = url.indexOf('?');
    const clean = q > 0 ? url.substring(0, q) : url;
    return clean.length > 90 ? clean.substring(0, 90) + '...' : clean;
  }

  reportCloudFrontBlock(url, headers) {
    if (this.cloudFrontBlockLogged || !this.isAnkamaAuthUri(url)) return;
    const server = this.safeHeader(headers, 'server');
    const cache = this.safeHeader(headers, 'x-cache');
    const block = (server && server.toLowerCase().includes('cloudfront')) ||
                  (cache && cache.toLowerCase().includes('cloudfront'));
    if (!block) return;
    this.cloudFrontBlockLogged = true;
    const requestId = this.safeHeader(headers, 'x-amz-cf-id');
    console.log(`[Auth BLOCKED] CloudFront 403 on ${url.slice(0,100)} Request-Id: ${requestId || '(not present)'}`);
    console.log('[Auth BLOCKED] Fix: Use a residential/mobile TCP egress. Datacenter IPs are refused by Ankama WAF.');
  }

  isAnkamaAuthUri(url) {
    return url.includes('auth.ankama.com') || url.includes('ankama.com');
  }

  safeHeader(headers, name) {
    if (!headers) return null;
    try {
      if (headers.getHeader) return headers.getHeader(name);
      for (const [k, v] of Object.entries(headers)) {
        if (k.toLowerCase() === name.toLowerCase()) return v;
      }
    } catch(e) {}
    return null;
  }

  // Step 1: Create guest token (like the game's requestWebAuthGuestToken)
  async createGuestToken() {
    console.log('[Auth] Step 1: Creating guest token...');
    const resp = await httpPost('https://auth.ankama.com/token/create-guest', { client_id: '18' });
    if (resp.status !== 200) {
      throw new Error(`Guest token creation failed: ${resp.status} ${resp.body.slice(0,200)}`);
    }
    this.guestToken = JSON.parse(resp.body).token;
    console.log(`[Auth] Guest token: ${this.guestToken.slice(0,30)}...`);
    return this.guestToken;
  }

  // Step 2: Generate PKCE (like the game's requestWebAuthKey)
  generatePKCE() {
    this.pkceVerifier = crypto.randomBytes(64).toString('base64url');
    this.pkceChallenge = crypto.createHash('sha256').update(this.pkceVerifier).digest('base64url');
    console.log('[Auth] Step 2: PKCE generated');
  }

  // Step 3: Build authorize URL
  buildAuthorizeUrl() {
    const url = 'https://auth.ankama.com/login/ankama-guest?' + new URLSearchParams({
      client_id: '18',
      code_challenge: this.pkceChallenge,
      code_challenge_method: 'S256',
      redirect_uri: this.redirectUri,
      origin_tracker: 'https://www.dofus-touch.com/',
      token: this.guestToken,
    });
    console.log(`[Auth] Step 3: Authorize URL built`);
    return url;
  }

  // Step 4: Handle WAF challenge — detect and re-navigate
  async handleWafChallenge(maxWaitMs = 25000) {
    console.log(`[Auth] Checking for WAF challenge (max ${maxWaitMs}ms)...`);
    const start = Date.now();
    while (Date.now() - start < maxWaitMs) {
      await new Promise(r => setTimeout(r, 1000));

      const wafInfo = await this.cdp.eval(`
        (() => {
          const text = document.body.innerText || '';
          const html = document.documentElement.innerHTML || '';
          return {
            url: window.location.href,
            title: document.title,
            hasError: text.includes('ERROR') || text.includes('error'),
            hasChallenge: text.includes('challenge') || text.includes('goku') || text.includes('WAF') || html.includes('gokuProps'),
            hasContinue: text.toLowerCase().includes('continue') || text.toLowerCase().includes('suivant') || text.toLowerCase().includes('accepter'),
            hasCode: window.location.href.includes('code='),
            hasDofusTouch: window.location.href.includes('dofustouch://'),
            bodySample: text.slice(0,300),
          };
        })()
      `, true, false);

      console.log(`[Auth WAF] ${JSON.stringify(wafInfo)}`);

      // Success: code in URL
      if (wafInfo.hasCode) {
        const m = wafInfo.url.match(/[?&]code=([^&]+)/);
        if (m) {
          this.authCode = decodeURIComponent(m[1]);
          console.log(`[Auth] SUCCESS! Code captured: ${this.authCode.slice(0,30)}...`);
          return { success: true, code: this.authCode };
        }
      }

      // Deep link intercepted
      if (wafInfo.hasDofusTouch) {
        const m = wafInfo.url.match(/code=([^&]+)/);
        if (m) {
          this.authCode = decodeURIComponent(m[1]);
          console.log(`[Auth] SUCCESS! Code from deep link: ${this.authCode.slice(0,30)}...`);
          return { success: true, code: this.authCode };
        }
      }

      // Click CONTINUE button if present
      if (wafInfo.hasContinue) {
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

      // WAF challenge detected — re-navigate after delay (Windows behavior: 4.5s delay, up to 5 attempts)
      if (wafInfo.hasChallenge || (wafInfo.hasError && !wafInfo.hasCode)) {
        this.wafAttempts++;
        this.wafLastAt = new Date();
        console.log(`[Auth WAF] Challenge attempt ${this.wafAttempts}/${this.maxWafAttempts}`);

        if (this.wafAttempts > this.maxWafAttempts) {
          console.log('[Auth WAF] Gave up after max attempts');
          this.wafGaveUp = true;
          return { success: false, reason: 'waf_gave_up' };
        }

        // Re-navigate to the WAF URL (Windows re-requests the same URL after cookie lands)
        const currentUrl = wafInfo.url;
        if (this.wafUrl) {
          console.log(`[Auth WAF] Re-navigating after 4500ms delay...`);
          await new Promise(r => setTimeout(r, 4500));
          if (this.deepLinkDispatched) return { success: false, reason: 'deep_link_dispatched' };
          try {
            await this.cdp.send('Page.navigate', { url: this.wafUrl });
            await new Promise(r => setTimeout(r, 3000));
          } catch(e) {
            console.log(`[Auth WAF] Re-navigate error: ${e.message}`);
          }
          continue;
        }
      }

      // No error/challenge — page might have loaded successfully
      if (!wafInfo.hasError && !wafInfo.hasChallenge && !wafInfo.hasContinue) {
        // Check again for code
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

  // Step 5: Navigate to authorize URL and handle WAF/CONTINUE
  async navigateOAuthUrl(url, label = '') {
    console.log(`[Auth] Navigating${label ? ' (' + label + ')' : ''}: ${url.slice(0,120)}...`);
    this.cdp.clearEvents();
    await this.cdp.send('Page.navigate', { url });
    await new Promise(r => setTimeout(r, 5000));
    return await this.handleWafChallenge(25000);
  }

  // Step 6: Watch for auth code from any navigation
  async watchForAuthCode(timeoutMs = 30000) {
    console.log(`[Auth] Watching for auth code for ${timeoutMs}ms...`);
    const start = Date.now();
    while (Date.now() - start < timeoutMs) {
      await new Promise(r => setTimeout(r, 1000));
      const loc = await this.cdp.eval('window.location.href', true, false);
      if (loc.includes('code=')) {
        const m = loc.match(/[?&]code=([^&]+)/);
        if (m) {
          this.authCode = decodeURIComponent(m[1]);
          console.log(`[Auth] Code captured: ${this.authCode.slice(0,30)}...`);
          return true;
        }
      }
      if (loc.includes('dofustouch://')) {
        const m = loc.match(/code=([^&]+)/);
        if (m) {
          this.authCode = decodeURIComponent(m[1]);
          console.log(`[Auth] Code from deep link: ${this.authCode.slice(0,30)}...`);
          return true;
        }
      }
    }
    console.log('[Auth] Timeout waiting for auth code');
    return false;
  }

  // Step 7: Exchange code for access token (host-side fallback like Windows)
  async exchangeCodeForToken() {
    if (!this.authCode) {
      throw new Error('No auth code to exchange');
    }
    if (!this.pkceVerifier) {
      throw new Error('No PKCE verifier');
    }

    console.log('[Auth] Step 7: Exchanging code for access token...');

    // Try host-side exchange with cookies (Windows Test B variants)
    const body = `grant_type=authorization_code&client_id=18&code=${encodeURIComponent(this.authCode)}&code_verifier=${encodeURIComponent(this.pkceVerifier)}&redirect_uri=${encodeURIComponent(this.redirectUri)}`;

    // Try with cookies collected from the browser
    const cookies = await this.cdp.send('Network.getCookies', { urls: ['https://auth.ankama.com/'] });
    let cookieHeader = '';
    if (cookies && cookies.cookies) {
      cookieHeader = cookies.cookies.map(c => `${c.name}=${c.value}`).join('; ');
    }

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

          // Save token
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

  // Step 8: Inject code back into game via deep link
  async injectCodeIntoGame() {
    if (!this.authCode) {
      throw new Error('No auth code to inject');
    }

    console.log('[Auth] Step 8: Injecting code into game...');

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

    // Also try posting via webview message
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

  // Step 9: Trigger the game's own guest login flow
  async triggerGameGuestLogin() {
    console.log('[Auth] Triggering game guest login...');

    // Pre-seed guest credentials like C# host does
    await this.cdp.eval(`
      (() => {
        var raw = localStorage.getItem('dofus.1');
        var prefs = {};
        if (raw) { try { prefs = JSON.parse(raw); } catch(e) { prefs = {}; } }
        var existing = prefs['all#guestAccount'];
        if (!existing || !existing.login) {
          prefs['all#guestAccount'] = { login: '[GUEST]seed', password: 'seed' };
          localStorage.setItem('dofus.1', JSON.stringify(prefs));
          return 'Pre-seeded guest credentials';
        }
        return 'Already has guest credentials';
      })()
    `, true, false);

    // Try playWithGuest
    const result = await this.cdp.eval(`
      (() => {
        var ls = window.gui && window.gui.loginScreen;
        if (ls && typeof ls.playWithGuest === 'function') {
          try { ls.playWithGuest(); return 'Called playWithGuest()'; } catch(e) { return 'Error: ' + String(e); }
        }
        return 'playWithGuest not available';
      })()
    `, true, false);
    console.log(`[Auth] ${result}`);

    return result;
  }

  // Run the full dynamic auth flow
  async runFullFlow() {
    console.log('=== DYNAMIC AUTH FLOW — Windows Parity on Linux ===\n');

    await this.connect();
    await this.waitForLoad();

    // Let the game try its own flow first
    await this.triggerGameGuestLogin();

    // Watch for code from game flow
    const gameSuccess = await this.watchForAuthCode(15000);
    if (gameSuccess) {
      await this.exchangeCodeForToken();
      await this.injectCodeIntoGame();
      console.log('\n=== AUTH FLOW COMPLETE (game-driven) ===');
      return true;
    }

    // Fallback: direct OAuth navigation with full WAF handling
    console.log('\n[Auth] Game flow produced no code. Trying direct OAuth navigation...');

    await this.createGuestToken();
    this.generatePKCE();

    const authUrl = this.buildAuthorizeUrl();
    const result = await this.navigateOAuthUrl(authUrl, 'direct');

    if (result.success) {
      await this.exchangeCodeForToken();
      await this.injectCodeIntoGame();
      console.log('\n=== AUTH FLOW COMPLETE (direct navigation) ===');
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
    console.log('Usage: node dynamic_auth_full.js <CDP_PAGE_URL>');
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
