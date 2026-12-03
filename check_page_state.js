// Check current page state of the Dofus Touch client
const { CDP } = require('./harness.js');
const cdpUrl = process.argv[2] || null;

async function main() {
  if (!cdpUrl) {
    console.log('Usage: node check_page_state.js <CDP_PAGE_URL>');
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

  const info = await cdp.eval(`
    (() => ({
      url: window.location.href,
      title: document.title,
      readyState: document.readyState,
      bodyText: document.body.innerText ? document.body.innerText.slice(0,800) : '',
      gui: !!window.gui,
      loginScreen: window.gui ? !!window.gui.loginScreen : false,
      dofus: !!window.dofus,
      connectionManager: window.dofus ? !!window.dofus.connectionManager : false,
      hasError: document.body.innerText ? document.body.innerText.includes('ERROR') : false,
      hasContinue: document.body.innerText ? document.body.innerText.toLowerCase().includes('continue') : false,
      hasGuest: document.body.innerText ? document.body.innerText.toLowerCase().includes('guest') : false,
      appVersion: window.appInfo && window.appInfo.version,
      buildVersion: window.buildVersion,
    }))()
  `, true, false);
  console.log('PAGE STATE:', JSON.stringify(info, null, 2));

  // Check login screen details if available
  if (info.gui && info.loginScreen) {
    const lsInfo = await cdp.eval(`
      (() => {
        var ls = window.gui.loginScreen;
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
    console.log('LOGIN SCREEN:', JSON.stringify(lsInfo));
  }

  process.exit(0);
}

main().catch(e => { console.error('Fatal:', e.message); process.exit(1); });
