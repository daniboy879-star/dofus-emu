// Wait for WAF challenge.js to auto-solve and redirect
const { CDP } = require('./harness.js');

async function main() {
  const cdpUrl = process.argv[2] || null;
  if (!cdpUrl) {
    console.log('Usage: node waf_wait.js <CDP_PAGE_URL>');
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

  // Wait up to 60 seconds for the WAF challenge to resolve
  const start = Date.now();
  while (Date.now() - start < 60000) {
    await new Promise(r => setTimeout(r, 1000));

    const info = await cdp.eval(`
      (() => ({
        url: window.location.href,
        title: document.title,
        bodyText: document.body.innerText ? document.body.innerText.slice(0,200) : '',
        hasCode: window.location.href.includes('code='),
        hasDofusTouch: window.location.href.includes('dofustouch://'),
        cookies: document.cookie ? document.cookie.slice(0,200) : '',
        hasGokuProps: typeof window.gokuProps !== 'undefined',
      }))()
    `, true, false);

    console.log(`[${Math.floor((Date.now()-start)/1000)}s] url=${info.url.slice(0,100)} code=${info.hasCode} dofustouch=${info.hasDofusTouch} cookies=${info.cookies ? 'yes' : 'no'}`);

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
  }

  console.log('Timeout waiting for WAF challenge to resolve');
  process.exit(1);
}

main().catch(e => { console.error('Fatal:', e.message); process.exit(1); });
