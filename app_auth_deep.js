const { CDP } = require('./harness.js');
const sleep = (ms) => new Promise(r => setTimeout(r, ms));
(async () => {
  const cdp = new CDP(process.argv[2]);
  await cdp.connect();
  await cdp.enableDomains();
  const info = await cdp.eval(`(function(){
    var m=document.querySelector('meta');
    return {url:location.href, title:document.title, html:(document.documentElement?document.documentElement.outerHTML:'').slice(0,1200)};
  })()`, true, false);
  console.log('PAGE', JSON.stringify(info, null, 2));
  let cookies = [];
  try {
    const r = await cdp.send('Network.getAllCookies', {});
    cookies = (r.result || r).cookies || [];
  } catch (e) { console.log('cookie err', e.message); }
  console.log('COOKIES');
  for (const c of cookies) console.log(JSON.stringify({name:c.name,domain:c.domain,value:(c.value||'').slice(0,20)+'...',sameSite:c.sameSite,path:c.path}));
  const auth = cookies.filter(c => /ankama|dofus/.test(c.domain));
  const cookieHeader = auth.map(c => c.name + '=' + c.value).join('; ');
  const url = info.url;
  for (const ua of [
    'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36',
    'Mozilla/5.0 (Linux; Android 10; SM-A515F Build/QP1A.190711.020; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/83.0.4103.106 Mobile Safari/537.36'
  ]) {
    try {
      const r = await fetch(url, { headers: { 'user-agent': ua, cookie: cookieHeader, 'accept': 'text/html' }, redirect: 'manual' });
      const body = await r.text();
      console.log('FETCH', ua.slice(0, 40), '->', r.status, 'loc=', r.headers.get('location'), 'cache=', r.headers.get('x-cache'), 'body=', body.replace(/\s+/g,' ').slice(0,180));
    } catch (e) { console.log('fetch err', e.message); }
  }
  await cdp.ws.close();
  process.exit(0);
})().catch(e => { console.error(e.message); process.exit(1); });
