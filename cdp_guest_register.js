// Try the client's own guest registration flow
const { CDP } = require('./harness.js');
const cdpUrl = process.argv[2] || null;

async function main() {
  if (!cdpUrl) {
    console.log('Usage: node cdp_guest_register.js <CDP_PAGE_URL>');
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

  // Pre-seed guest credentials
  const guestLogin = '[GUEST]fc49c6588f3cecc1255';
  const guestPass = '4o7nArsA2D4I';

  await cdp.eval(`
    (() => {
      var seedLogin = '__LOGIN__';
      var seedPass = '__PASS__';
      var raw = localStorage.getItem('dofus.1');
      var prefs = {};
      if (raw) { try { prefs = JSON.parse(raw); } catch(e) { prefs = {}; } }
      var existing = prefs['all#guestAccount'];
      if (!existing || !existing.login) {
        prefs['all#guestAccount'] = { login: seedLogin, password: seedPass };
        localStorage.setItem('dofus.1', JSON.stringify(prefs));
        return 'Pre-seeded guest credentials';
      } else {
        return 'Keeping existing identity for ' + existing.login;
      }
    })()
  `.replace('__LOGIN__', guestLogin).replace('__PASS__', guestPass), true, false);

  // Check what's available on login screen
  const lsInfo = await cdp.eval(`
    (() => {
      var ls = window.gui && window.gui.loginScreen;
      if (!ls) return { error: 'no loginScreen' };
      var info = {
        hasPlayWithGuest: typeof ls.playWithGuest === 'function',
        hasCreateGuest: typeof ls._createGuest === 'function',
        hasGetGuestAccount: typeof ls.getGuestAccount === 'function',
      };
      try { info.guestAccount = JSON.stringify(ls.getGuestAccount ? ls.getGuestAccount() : null); } catch(e) { info.guestAccount = 'ERR: ' + e.message; }
      return info;
    })()
  `, true, false);
  console.log('Login screen:', JSON.stringify(lsInfo));

  // Try __dfRegisterGuest on window
  const registerResult = await cdp.eval(`
    (() => {
      if (typeof window.__dfRegisterGuest === 'function') {
        try {
          var result = window.__dfRegisterGuest();
          return 'CALLED __dfRegisterGuest(): ' + JSON.stringify(result);
        } catch(e) {
          return 'ERROR __dfRegisterGuest: ' + String(e);
        }
      } else {
        return '__dfRegisterGuest not defined';
      }
    })()
  `, true, false);
  console.log('Register:', registerResult);

  // Wait for WS events
  await new Promise(r => setTimeout(r, 5000));

  const wsEvents = cdp.getEvents('Network.webSocketFrameSent').concat(cdp.getEvents('Network.webSocketFrameReceived'));
  console.log('WS events:', wsEvents.length);
  for (const e of wsEvents) {
    try {
      const p = JSON.parse((e.params.response || {}).payloadData || '');
      const dir = e.method.includes('Sent') ? '->' : '<-';
      if (typeof p === 'object' && p !== null) {
        const mt = p._messageType || p.call || '?';
        console.log(dir, mt, JSON.stringify(p).slice(0,300));
      } else {
        console.log(dir, '(non-JSON)', String(p).slice(0,100));
      }
    } catch(err) {}
  }

  process.exit(0);
}

main().catch(e => { console.error('Fatal:', e.message); process.exit(1); });
