// Dump the CAPTCHA grid: clickable tiles, bounding boxes, background images.
const { CDP } = require('./harness.js');
const fs = require('fs');
const sleep = (ms) => new Promise(r => setTimeout(r, ms));

async function main() {
  const cdp = new CDP(process.argv[2]);
  await cdp.connect();
  await cdp.enableDomains();

  const info = await cdp.eval(`(function(){
    // find elements with a background-image, plus images, within viewport
    const out=[];
    const all=[...document.querySelectorAll('*')];
    for(const el of all){
      const cs=getComputedStyle(el);
      const bg=cs.backgroundImage||'';
      if(bg && bg!=='none' && /url\\(/.test(bg)){
        const r=el.getBoundingClientRect();
        if(r.width>=40 && r.height>=40 && r.top<window.innerHeight && r.left<window.innerWidth){
          out.push({tag:el.tagName, cls:(el.className||'').toString().slice(0,50), x:Math.round(r.left), y:Math.round(r.top), w:Math.round(r.width), h:Math.round(r.height), bg:bg.slice(0,90)});
        }
      }
    }
    return {title:document.title, text:((document.body&&document.body.innerText)||'').replace(/\\s+/g,' ').slice(0,200), tiles:out.slice(0,40), vw:window.innerWidth, vh:window.innerHeight};
  })()`, true, false);
  console.log(JSON.stringify(info, null, 2));

  try {
    const r = await cdp.send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false });
    const d = r.result || r;
    if (d.data) { fs.writeFileSync('/tmp/captcha_grid.png', Buffer.from(d.data, 'base64')); console.log('saved /tmp/captcha_grid.png'); }
  } catch (e) { console.log('shot err', e.message); }

  await cdp.ws.close();
  process.exit(0);
}
main().catch(e => { console.error('Fatal:', e.message); process.exit(1); });
