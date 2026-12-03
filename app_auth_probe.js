const { CDP } = require('./harness.js');
const fs = require('fs');
const sleep = (ms) => new Promise(r => setTimeout(r, ms));
(async () => {
  const cdp = new CDP(process.argv[2]);
  await cdp.connect();
  await cdp.enableDomains();
  const st = await cdp.eval(`(function(){return {url:location.href,title:document.title,text:((document.body&&document.body.innerText)||'').replace(/\\s+/g,' ').slice(0,500), links:[...document.querySelectorAll('a,button')].map(a=>({t:(a.innerText||'').trim().slice(0,40),h:a.href||''})).slice(0,10)};})()`, true, false);
  console.log(JSON.stringify(st, null, 2));
  try {
    const r = await cdp.send('Page.captureScreenshot', { format: 'png' });
    const d = r.result || r;
    if (d.data) { fs.writeFileSync('/tmp/app_auth.png', Buffer.from(d.data, 'base64')); console.log('shot /tmp/app_auth.png'); }
  } catch (e) { console.log('shot err', e.message); }
  await cdp.ws.close();
  process.exit(0);
})().catch(e => { console.error(e.message); process.exit(1); });
