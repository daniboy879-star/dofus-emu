// Dynamic Auth Manager v2
// Lets the game client drive the OAuth flow naturally (like on Android),
// we observe via CDP and assist with WAF challenges, continue buttons,
// and code capture/injection.

const { CDP } = require('./harness.js');

class DynamicAuthManagerV2 {
  constructor(cdpUrl) {
    this.cdpUrl = cdpUrl;
    this.cdp = null;
    this.authCode = null;
    this.accessToken = null;
    this.redirectUri = 'https://dt-proxy-production-login.ankama-games.com/authorized';
    this.observedUrls = new Set();
  }

  async connect() {
    this.cdp = new CDP(this.cdpUrl);
    await this.cdp.connect();
    await this.cdp.enableDomains();
    console.log('[Auth] CDP connected');

    // Monitor all network responses for auth-related URLs
    setInterval(() => {
      const events = this.cdp.getEvents();
      for (const e of events) {
        if (e.method === 'Network.responseReceived') {
          const resp = e.params.response || {};
          const url = resp.url || '';
          if (url.includes('auth.ankama.com') && !this.observedUrls.has(url)) {
            this.observedUrls.add(url);
            console.log(`[Auth] ${resp.status} ${url.slice(0,140)}`);
          }
        }
        if (e.method === 'Network.requestWillBeSent') {
          const req = e.params.request || {};
          const url = req.url || '';
          if (url.includes('auth.ankama.com/login/ankama-guest/authorize') && !this.observedUrls.has(url)) {
            this.observedUrls.add(url);
            console.log(`[Auth] REQUEST ${url.slice(0,140)}`);
          }
        }
        if (e.method === 'Network.webSocketFrameReceived') {
          const payload = (e.params.response || {}).payloadData || '';
          if (payload.includes('HelloConnect') || payload.includes('ConnectionFailed') || payload.includes('IdentificationFailed') || payload.includes('CredentialsAcknowledgement')) {
            console.log(`[Auth WS] <= ${payload.slice(0,200)}`);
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

  // Trigger the game's own guest login flow
  async triggerGameGuestLogin() {
    console.log('[Auth] Triggering game guest login flow...');

    // First check login screen state
    const lsInfo = await this.cdp.eval(`
      (() => {
        var ls = window.gui && window.gui.loginScreen;
        if (!ls) return { error: 'no loginScreen' };
        return {
          isVisible: typeof ls.isVisible === 'function' ? ls.isVisible() : 'unknown',
          hasPlayWithGuest: typeof ls.playWithGuest === 'function',
          hasCreateGuest: typeof ls._createGuest === 'function',
          hasGetGuestAccount: typeof ls.getGuestAccount === 'function',
          guestAccount: (() => { try { return JSON.stringify(ls.getGuestAccount ? ls.getGuestAccount() : null); } catch(e) { return 'ERR'; } })(),
          hasGuest: typeof ls.hasGuestAccount === 'function' ? ls.hasGuestAccount() : 'unknown',
          hasAccount: typeof ls.hasAccount === 'function' ? ls.hasAccount() : 'unknown',
        };
      })()
    `, true, false);
    console.log('[Auth] Login screen:', JSON.stringify(lsInfo));

    // Trigger playWithGuest - this is what the game does when user clicks "Play as a guest"
    const result = await this.cdp.eval(`
      (() => {
        var ls = window.gui.loginScreen;
        try {
          console.log('[Game] Calling playWithGuest()...');
          ls.playWithGuest();
          return 'Called playWithGuest()';
        } catch(e) {
          return 'Error: ' + String(e);
        }
      })()
    `, true, false);
    console.log(`[Auth] ${result}`);

    return result;
  }

  // Handle WAF challenge - detect and wait for it to resolve
  async handleWafChallenge(maxWaitMs = 15000) {
    console.log('[Auth] Checking for WAF challenge...');
    
    const start = Date.now();
    while (Date.now() - start < maxWaitMs) {
      await new Promise(r => setTimeout(r, 1000));
      
      const wafInfo = await this.cdp.eval(`
        (() => {
          const text = document.body.innerText || '';
          const html = document.documentElement.innerHTML || '';
          return {
            url: window.location.href,
            hasError: text.includes('ERROR'),
            hasChallenge: text.includes('challenge') || text.includes('goku') || text.includes('WAF') || html.includes('gokuProps'),
            hasContinue: text.toLowerCase().includes('continue'),
            hasCode: window.location.href.includes('code='),
            bodySample: text.slice(0,200),
            title: document.title,
          };
        })()
      `, true, false);
      
      console.log(`[Auth] WAF check: ${JSON.stringify(wafInfo)}`);
      
      if (wafInfo.hasCode) {
        console.log('[Auth] Code found in URL!');
        return wafInfo;
      }
      
      if (!wafInfo.hasError && !wafInfo.hasChallenge && !wafInfo.hasContinue) {
        // Page might have loaded successfully
        console.log('[Auth] Page loaded without error/challenge');
        return wafInfo;
      }
      
      // If there's a continue button, click it
      if (wafInfo.hasContinue) {
        console.log('[Auth] Clicking continue button...');
        await this.cdp.eval(`
          (() => {
            const buttons = Array.from(document.querySelectorAll('button, a, input[type=button], input[type=submit]'));
            for (const btn of buttons) {
              const text = (btn.innerText || btn.textContent || '').toLowerCase();
              if (text.includes('continue') || text.includes('suivant') || text.includes('accepter') || text.includes('accept') || text.includes('valider')) {
                btn.click();
                return 'clicked: ' + btn.tagName + ' ' + text;
              }
            }
            return 'no continue button found';
          })()
        `, true, false);
        await new Promise(r => setTimeout(r, 3000));
      }
    }
    
    return null;
  }

  // Navigate to an OAuth URL and handle challenges
  async navigateOAuthUrl(url, label = '') {
    console.log(`[Auth] Navigating to OAuth URL${label ? ' (' + label + ')' : ''}: ${url.slice(0,120)}...`);
    
    this.cdp.clearEvents();
    await this.cdp.send('Page.navigate', { url });
    await new Promise(r => setTimeout(r, 5000));
    
    const result = await this.handleWafChallenge(15000);
    
    // Check for code in URL
    const loc = await this.cdp.eval('window.location.href', true, false);
    if (loc.includes('code=')) {
      const m = loc.match(/[?&]code=([^&]+)/);
      if (m) {
        this.authCode = decodeURIComponent(m[1]);
        console.log(`[Auth] SUCCESS! Code captured: ${this.authCode.slice(0,30)}...`);
        return true;
      }
    }
    
    console.log(`[Auth] No code in URL after navigation. Final URL: ${loc.slice(0,150)}`);
    return false;
  }

  // Capture the auth code from any page navigation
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
          console.log(`[Auth] Code captured from URL: ${this.authCode.slice(0,30)}...`);
          return true;
        }
      }
      
      // Also check for dofustouch:// deep link URLs
      if (loc.includes('dofustouch://')) {
        const m = loc.match(/code=([^&]+)/);
        if (m) {
          this.authCode = decodeURIComponent(m[1]);
          console.log(`[Auth] Code captured from deep link: ${this.authCode.slice(0,30)}...`);
          return true;
        }
      }
    }
    
    console.log('[Auth] Timeout waiting for auth code');
    return false;
  }

  // Inject code back into game via deep link
  async injectCodeIntoGame() {
    if (!this.authCode) {
      throw new Error('No auth code to inject');
    }

    console.log('[Auth] Injecting code into game via deep link...');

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

  // Run the full dynamic auth flow - let the game drive it
  async runFullFlow() {
    console.log('=== DYNAMIC AUTH FLOW v2 START ===\n');

    await this.connect();
    await this.waitForLoad();

    // Step 1: Trigger the game's own guest login flow
    await this.triggerGameGuestLogin();

    // Step 2: Watch for auth code (the game should open the OAuth URL)
    const success = await this.watchForAuthCode(30000);
    
    if (!success) {
      console.log('\n[Auth] No auth code captured from game flow');
      console.log('[Auth] Trying direct OAuth navigation as fallback...');
      
      // Fallback: try to navigate to the authorize URL directly
      // First create a guest token
      const crypto = require('crypto');
      const https = require('https');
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
            res.on('end', () => resolve({ status: res.statusCode, body: body, headers: res.headers }));
          });
          req.on('error', reject);
          req.write(body);
          req.end();
        });
      }
      
      const createResp = await httpPost('https://auth.ankama.com/token/create-guest', { client_id: '18' });
      if (createResp.status === 200) {
        const guestToken = JSON.parse(createResp.body).token;
        console.log(`[Auth] Got guest token: ${guestToken.slice(0,30)}...`);
        
        const pkceVerifier = crypto.randomBytes(64).toString('base64url');
        const pkceChallenge = crypto.createHash('sha256').update(pkceVerifier).digest('base64url');
        
        const authUrl = 'https://auth.ankama.com/login/ankama-guest?' + new URLSearchParams({
          client_id: '18',
          code_challenge: pkceChallenge,
          code_challenge_method: 'S256',
          redirect_uri: this.redirectUri,
          origin_tracker: 'https://www.dofus-touch.com/',
          token: guestToken,
        });
        
        const directSuccess = await this.navigateOAuthUrl(authUrl, 'direct');
        if (directSuccess) {
          await this.injectCodeIntoGame();
          console.log('\n=== DYNAMIC AUTH FLOW v2 COMPLETE ===');
          return true;
        }
      }
      
      console.log('\n=== DYNAMIC AUTH FLOW v2 FAILED ===');
      return false;
    }

    await this.injectCodeIntoGame();
    console.log('\n=== DYNAMIC AUTH FLOW v2 COMPLETE ===');
    return true;
  }
}

module.exports = { DynamicAuthManagerV2 };

if (require.main === module) {
  const cdpUrl = process.argv[2] || null;
  if (!cdpUrl) {
    console.log('Usage: node dynamic_auth_v2.js <CDP_PAGE_URL>');
    process.exit(1);
  }

  const mgr = new DynamicAuthManagerV2(cdpUrl);
  mgr.runFullFlow().then(success => {
    if (success) {
      console.log('\n[AUTH] Dynamic auth flow v2 completed successfully!');
    } else {
      console.log('\n[AUTH] Dynamic auth flow v2 failed.');
      process.exit(1);
    }
  }).catch(e => {
    console.error('[Auth] Fatal error:', e.message);
    process.exit(1);
  });
}
