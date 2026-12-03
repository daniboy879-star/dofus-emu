// Call _createGuest() directly - what the game does for new guest registration
const { CDP } = require('./harness.js');

async function main() {
  const cdpUrl = process.argv[2] || null;
  if (!cdpUrl) {
    console.log('Usage: node trigger_create_guest.js <CDP_PAGE_URL>');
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

  // Check what's available
  const info = await cdp.eval(`
    (() => {
      var ls = window.gui && window.gui.loginScreen;
      if (!ls) return { error: 'no loginScreen' };
      return {
        hasCreateGuest: typeof ls._createGuest === 'function',
        hasRegisterGuest: typeof window.__dfRegisterGuest === 'function',
        hasPlayWithGuest: typeof ls.playWithGuest === 'function',
        bodyText: document.body.innerText ? document.body.innerText.slice(0,200) : '',
      };
    })()
  `, true, false);
  console.log('Available:', JSON.stringify(info));

  // Try __dfRegisterGuest first (like C# code does)
  if (info.hasRegisterGuest) {
    console.log('Calling __dfRegisterGuest()...');
    const result = await cdp.eval(`
      (() => {
        try {
          var reg = window.__dfRegisterGuest();
          return 'Called __dfRegisterGuest(): ' + JSON.stringify(reg);
        } catch(e) {
          return 'Error: ' + String(e);
        }
      })()
    `, true, false);
    console.log('Result:', result);
  }

  // Then try _createGuest
  if (info.hasCreateGuest) {
    console.log('Calling _createGuest()...');
    const result = await cdp.eval(`
      (() => {
        try {
          var ls = window.gui.loginScreen;
          var result = ls._createGuest();
          return 'Called _createGuest(): ' + String(result);
        } catch(e) {
          return 'Error: ' + String(e);
        }
      })()
    `, true, false);
    console.log('Result:', result);
  }

  // Wait and watch for auth code / WAF / continue
  const start = Date.now();
  while (Date.now() - start < 90000) {
    await new Promise(r => setTimeout(r, 1000));

    const info2 = await cdp.eval(`
      (() => ({
        url: window.location.href,
        bodyText: document.body.innerText ? document.body.innerText.slice(0,300) : '',
        hasCode: window.location.href.includes('code='),
        hasDofusTouch: window.location.href.includes('dofustouch://'),
        hasError: document.body.innerText ? document.body.innerText.includes('ERROR') : false,
        hasContinue: document.body.innerText ? document.body.innerText.toLowerCase().includes('continue') : false,
        hasChallenge: document.body.innerText ? (document.body.innerText.includes('challenge') || document.body.innerText.includes('goku') || document.body.innerText.includes('WAF')) : false,
        cookies: document.cookie ? document.cookie.slice(0,200) : '',
      }))()
    `, true, false);

    console.log(`[${Math.floor((Date.now()-start)/1000)}s] url=${info2.url.slice(0,100)} code=${info2.hasCode} error=${info2.hasError} continue=${info2.hasContinue} challenge=${info2.hasChallenge} cookies=${info2.cookies ? 'yes' : 'no'}`);

    if (info2.hasCode) {
      const m = info2.url.match(/[?&]code=([^&]+)/);
      if (m) {
        console.log('SUCCESS! Code:', decodeURIComponent(m[1]));
        process.exit(0);
      }
    }

    if (info2.hasDofusTouch) {
      const m = info2.url.match(/code=([^&]+)/);
      if (m) {
        console.log('SUCCESS! Code from deep link:', decodeURIComponent(m[1]));
        process.exit(0);
      }
    }

    if (info2.hasContinue) {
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
