// Trigger the game's guest login flow via CDP
const { CDP } = require('./harness.js');

async function main() {
  const cdpUrl = process.argv[2] || null;
  if (!cdpUrl) {
    console.log('Usage: node trigger_guest.js <CDP_PAGE_URL>');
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

  // Check login screen state
  const lsInfo = await cdp.eval(`
    (() => {
      var ls = window.gui && window.gui.loginScreen;
      if (!ls) return { error: 'no loginScreen' };
      return {
        isVisible: typeof ls.isVisible === 'function' ? ls.isVisible() : 'unknown',
        hasPlayWithGuest: typeof ls.playWithGuest === 'function',
        hasCreateGuest: typeof ls._createGuest === 'function',
        hasGetGuestAccount: typeof ls.getGuestAccount === 'function',
        guestAccount: (() => { try { return JSON.stringify(ls.getGuestAccount ? ls.getGuestAccount() : null); } catch(e) { return 'ERR'; } })(),
        bodyText: document.body.innerText ? document.body.innerText.slice(0,200) : '',
      };
    })()
  `, true, false);
  console.log('Login screen:', JSON.stringify(lsInfo));

  // Pre-seed guest credentials like the C# host does
  await cdp.eval(`
    (() => {
      var raw = localStorage.getItem('dofus.1');
      var prefs = {};
      if (raw) { try { prefs = JSON.parse(raw); } catch(e) { prefs = {}; } }
      var existing = prefs['all#guestAccount'];
      if (!existing || !existing.login) {
        prefs['all#guestAccount'] = { login: '[GUEST]seed', password: 'seed' };
        localStorage.setItem('dofus.1', JSON.stringify(prefs));
        console.log('[Auth] Pre-seeded guest credentials');
      } else {
        console.log('[Auth] Already has guest credentials for ' + existing.login);
      }
      return 'done';
    })()
  `, true, false);

  // Trigger playWithGuest - this is what the game does when user clicks "Play as a guest"
  const result = await cdp.eval(`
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
  console.log('Guest login result:', result);

  // Wait and watch for auth code
  const start = Date.now();
  while (Date.now() - start < 60000) {
    await new Promise(r => setTimeout(r, 1000));

    const info = await cdp.eval(`
      (() => ({
        url: window.location.href,
        bodyText: document.body.innerText ? document.body.innerText.slice(0,200) : '',
        hasCode: window.location.href.includes('code='),
        hasDofusTouch: window.location.href.includes('dofustouch://'),
        hasError: document.body.innerText ? document.body.innerText.includes('ERROR') : false,
        hasContinue: document.body.innerText ? document.body.innerText.toLowerCase().includes('continue') : false,
        cookies: document.cookie ? document.cookie.slice(0,200) : '',
      }))()
    `, true, false);

    console.log(`[${Math.floor((Date.now()-start)/1000)}s] url=${info.url.slice(0,100)} code=${info.hasCode} error=${info.hasError} continue=${info.hasContinue} cookies=${info.cookies ? 'yes' : 'no'}`);

    if (info.hasCode) {
      const m = info.url.match(/[?&]code=([^&]+)/);
      if (m) {
        console.log('SUCCESS! Code:', decodeURIComponent(m[1]));
        process.exit(0);
      }
    }

    if (info.hasDofusTouch) {
      const m = info.url.match(/code=([^&]+)/);
      if (m) {
        console.log('SUCCESS! Code from deep link:', decodeURIComponent(m[1]));
        process.exit(0);
      }
    }

    // Click CONTINUE button if present
    if (info.hasContinue) {
      console.log('Clicking CONTINUE...');
      await cdp.eval(`
        (() => {
          const buttons = Array.from(document.querySelectorAll('button, a, input[type=button], input[type=submit], [role="button"]'));
          for (const btn of buttons) {
            const text = String(btn.textContent || btn.value || '').trim().toLowerCase();
            if (!text || text.length > 120) continue;
            if (/continue/i.test(text)) {
              try { btn.click(); return 'clicked continue'; } catch(e) { return 'click failed: ' + String(e); }
            }
          }
          return 'no continue button';
        })()
      `, true, false);
    }
  }

  console.log('Timeout waiting for auth code');
  process.exit(1);
}

main().catch(e => { console.error('Fatal:', e.message); process.exit(1); });
