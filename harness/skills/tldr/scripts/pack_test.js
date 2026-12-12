// QA for the layered pack: node pack_test.js PACK.html MODE   (MODE: tab | blob | srcdoc | nojs)
// Needs the playwright module (NODE_PATH) and Google Chrome (channel 'chrome'), or CHROME=/path/to/chrome.
const {chromium}=require('playwright');const fs=require('fs'),os=require('os'),path=require('path');
const FILE=path.resolve(process.argv[2]);
const html=fs.readFileSync(FILE,'utf8');
const TMP=fs.mkdtempSync(path.join(os.tmpdir(),'packtest-'));fs.mkdirSync(TMP+'/shots');process.chdir(TMP);
const SHOTS=process.env.SHOTS?path.resolve(process.env.SHOTS):TMP+'/shots';fs.mkdirSync(SHOTS,{recursive:true});
fs.writeFileSync(TMP+'/host.html','<!doctype html><meta charset=utf-8><body style="margin:0"><h3 style="position:absolute;left:-9999px">HOST APP</h3><iframe id=f sandbox="allow-scripts" style="width:100%;height:100vh;border:0"></iframe>');
const LAND=14;  // design C: a level lands 14 px under the bar
let fails=0;const ok=(c,m)=>{console.log((c?'  ok   ':'  FAIL ')+m);if(!c)fails++};
async function suite(frame,page,label,opts={}){
  console.log('== '+label);
  const ev=(fn,a)=>frame.evaluate(fn,a);
  const top=()=>ev(()=>Math.round(document.scrollingElement.scrollTop));
  await frame.waitForSelector('#mx-bar');
  // 1 depth bar: every step
  const n=await ev(()=>document.querySelectorAll('.mx-step').length);
  for(let i=n-1;i>=0;i--){
    await frame.locator('.mx-step').nth(i).click();await page.waitForTimeout(1100);
    const r=await ev(i=>{const s=document.querySelectorAll('.mx-level')[i].getBoundingClientRect(),b=document.getElementById('mx-bar').getBoundingClientRect();return {d:Math.round(s.top-b.bottom),here:document.querySelectorAll('.mx-step')[i].classList.contains('is-here'),url:location.href}},i);
    ok(Math.abs(r.d-LAND)<=4&&r.here,`depth bar step ${i+1} lands (offset ${r.d}, here ${r.here})`);
    if(i==0)ok(!/#/.test(r.url.replace(/^blob:.*$/,'')),'address unchanged');
  }
  // 3 go one level deeper buttons
  const nb=await ev(()=>document.querySelectorAll('.mx-foot .mx-btn').length);
  for(let i=0;i<nb;i++){await frame.locator('.mx-foot .mx-btn').nth(i).click();await page.waitForTimeout(1100);
    const want=i<nb-1?i+1:-1;
    const d=await ev(i=>Math.round(document.querySelectorAll('.mx-level')[i<0?0:i].getBoundingClientRect().top-document.getElementById('mx-bar').getBoundingClientRect().bottom),want);ok(Math.abs(d-LAND)<=4,`level-end button ${i+1} -> ${want<0?'top':'level '+(want+1)} (${d})`)}
  // the small dolls at the foot of level 1 lead to each level
  const nn=await ev(()=>document.querySelectorAll('#mx-l1 .mx-dolls a').length);
  ok(nn===n,`level 1 has one doll per level (${nn}/${n})`);
  for(let i=0;i<nn;i++){await ev(()=>scrollTo(0,0));await page.waitForTimeout(150);await ev(()=>document.querySelector('#mx-l1 .mx-foot').scrollIntoView({block:'center'}));await page.waitForTimeout(150);await frame.locator('#mx-l1 .mx-dolls a').nth(i).click();await page.waitForTimeout(1100);
    const d=await ev(i=>Math.round(document.querySelectorAll('.mx-level')[i].getBoundingClientRect().top-document.getElementById('mx-bar').getBoundingClientRect().bottom),i);ok(Math.abs(d-LAND)<=4,`doll ${i+1} lands (${d})`)}
  // 4 doors: every door, and the way back
  const doors=await ev(()=>{const all=[];
    document.querySelectorAll('.mx-doc').forEach(h=>{const k=h.dataset.doc;if(h.shadowRoot)h.shadowRoot.querySelectorAll('.mx-door').forEach((b,i)=>all.push([k,i]))});return all});
  
  let good=0,back=0;
  for(const [k,i] of doors){
    const res=await ev(async([k,i])=>{const b=document.getElementById('mx-doc-'+k).shadowRoot.querySelectorAll('.mx-door')[i];
      document.querySelectorAll('.mx-doc').forEach(h=>h.shadowRoot&&h.shadowRoot.querySelectorAll('.mx-flash').forEach(x=>x.classList.remove('mx-flash')));
      b.scrollIntoView({block:'center'});b.click();await new Promise(r=>setTimeout(r,120));
      let f=null;document.querySelectorAll('.mx-doc').forEach(h=>{if(!f&&h.dataset.doc!==k&&h.shadowRoot)f=h.shadowRoot.querySelector('.mx-flash')});const bar=document.getElementById('mx-bar').getBoundingClientRect().bottom;
      const t=f?f.getBoundingClientRect().top:-9999;const landed=f&&t>=bar-2&&t<innerHeight*0.6;
      const lab=b.querySelector('small').textContent,tt=f?f.textContent.trim().slice(0,60):'';
      const chip=document.getElementById('mx-return');const shown=!chip.hidden;chip.click();await new Promise(r=>setTimeout(r,120));
      const br=b.getBoundingClientRect();const returned=br.top>0&&br.bottom<innerHeight&&chip.hidden;
      if(f)f.classList.remove('mx-flash');
      return {landed,shown,returned,lab,tt,t:Math.round(t)}},[k,i]);
    if(res.landed&&res.shown)good++;else console.log('     door',k,i,JSON.stringify(res));
    if(res.returned)back++;
    if(opts.list)console.log(`     ${k}[${i}] "${res.lab}" -> "${res.tt}"`);
  }
  ok(good==doors.length,`doors land on target: ${good}/${doors.length}`);ok(back==doors.length,`return chip brings back: ${back}/${doors.length}`);
  // real click on one door + chip (hit testing)
  if(doors.length){const [dk,di]=doors[Math.min(3,doors.length-1)];
    await ev(([k,i])=>document.getElementById('mx-doc-'+k).shadowRoot.querySelectorAll('.mx-door')[i].scrollIntoView({block:'center'}),[dk,di]);
    await frame.locator('#mx-doc-'+dk+' .mx-door').nth(di).click();await page.waitForTimeout(250);
    ok(await ev(()=>!document.getElementById('mx-return').hidden),'real click on a door shows the return chip');
    await frame.locator('#mx-return').click();await page.waitForTimeout(250);
    ok(await ev(()=>document.getElementById('mx-return').hidden),'real click on the chip returns');}
  // 5 the first in-document link of a derived level (the short version)
  const il=await ev(()=>{for(const h of document.querySelectorAll('.mx-doc')){const a=h.shadowRoot&&[...h.shadowRoot.querySelectorAll('a[href^="#"]')].find(a=>a.getAttribute('href').length>1&&h.shadowRoot.getElementById(a.getAttribute('href').slice(1)));if(a)return [h.dataset.doc,a.getAttribute('href')]}return null});
  if(il){await ev(k=>document.getElementById('mx-doc-'+k).scrollIntoView(),il[0]);
    await frame.locator('#mx-doc-'+il[0]+' a[href="'+il[1]+'"]').first().click();await page.waitForTimeout(700);
    const pr=await ev(([k,h])=>Math.round(document.getElementById('mx-doc-'+k).shadowRoot.getElementById(h.slice(1)).getBoundingClientRect().top),il);
    ok(pr>0&&pr<300,`in-document link ${il[1]} scrolls to its target (${pr})`);
    ok(await ev(()=>!!document.getElementById('mx-bar')),'page still there after link click');}
  // 6 player
  const hasV=await ev(()=>!!document.getElementById('mx-v'));
  if(!hasV)console.log('  skip  player checks: no video in this pack');
  const V2=await ev(()=>[...document.querySelectorAll('#mx-voice button')].map(b=>b.dataset.voice));
  if(hasV){
  await frame.locator('.mx-step').nth(0).click();await page.waitForTimeout(600);
  const pv=await ev(()=>{const v=document.getElementById('mx-v');return {vis:!!v&&v.getBoundingClientRect().height>100,src:(v.querySelector('source').src||'').slice(0,5),can:v.canPlayType('video/mp4; codecs="avc1.640028, mp4a.40.2"'),tracks:v.textTracks.length}});
  ok(pv.vis&&pv.tracks==V2.length&&(V2.length<2||await ev(()=>!document.getElementById('mx-voice').hidden)),'native video shown, '+JSON.stringify(pv));
  if(pv.can&&!process.env.NOPLAY){
    await ev(()=>{const v=document.getElementById('mx-v');v.muted=false;return v.play().catch(e=>String(e))});
    for(let k=0;k<20&&await ev(()=>document.getElementById('mx-v').currentTime<1.2);k++)await page.waitForTimeout(500);  // a loaded machine starts slowly
    const s=await ev(()=>{const v=document.getElementById('mx-v');return {t:v.currentTime,paused:v.paused,w:v.videoWidth,src:v.currentSrc.slice(0,5)}});
    ok(s.t>1&&!s.paused&&s.w>0,`video plays (${JSON.stringify(s)})`);
    if(V2.length>1){const L2=V2[V2.length-1];
    await frame.locator('#mx-voice button[data-voice="'+L2+'"]').click();await page.waitForTimeout(1500);
    for(let k=0;k<20&&await ev(k=>{const v=document.getElementById('mx-v'),a=document.getElementById('mx-voice-'+k);return a.paused||Math.abs(a.currentTime-v.currentTime)>=.5},L2);k++)await page.waitForTimeout(500);
    const s3=await ev(k=>{const v=document.getElementById('mx-v'),a=document.getElementById('mx-voice-'+k);return {vm:v.muted,a:a.currentTime,v:v.currentTime,p:a.paused}},L2);
    ok(s3.vm&&!s3.p&&Math.abs(s3.a-s3.v)<.5,L2+' voice in sync: '+JSON.stringify(s3));
    await ev(()=>{const v=document.getElementById('mx-v');v.currentTime=Math.min(100,v.duration/2)});await page.waitForTimeout(900);
    const s4=await ev(k=>{const v=document.getElementById('mx-v'),a=document.getElementById('mx-voice-'+k);return [v.currentTime,a.currentTime]},L2);
    ok(Math.abs(s4[0]-s4[1])<.5,'seek keeps the voice in sync: '+s4.map(x=>x.toFixed(1)));
    await frame.locator('#mx-voice button[data-voice="'+V2[0]+'"]').click();await page.waitForTimeout(400);
    ok(await ev(k=>!document.getElementById('mx-v').muted&&document.getElementById('mx-voice-'+k).paused,L2),'back to the first voice');}
    await ev(()=>document.getElementById('mx-v').pause());await page.waitForTimeout(200);
    if(opts.shot)await page.screenshot({path:opts.shot});
  }}
  // 7 slide strip
  const si=await ev(()=>{const d=document.getElementById('mx-deck');return d?[...document.querySelectorAll('.mx-level')].indexOf(d.closest('.mx-level')):-1});
  if(si>=0){
  await frame.locator('.mx-step').nth(si).click();await page.waitForTimeout(700);
  for(let k=0;k<3;k++){await frame.locator('#mx-next').click();await page.waitForTimeout(500)}
  const c1=await ev(()=>document.getElementById('mx-count').textContent);ok(/^4 \//.test(c1),'slide arrows: '+c1);
  await frame.locator('#mx-prev').click();await page.waitForTimeout(500);
  const c2=await ev(()=>document.getElementById('mx-count').textContent);ok(/^3 \//.test(c2),'slide back: '+c2);
  // slides full screen
  await frame.locator('#mx-fs-open').click();await page.waitForTimeout(500);
  const f1=await ev(()=>({open:!document.getElementById('mx-lb').hidden,c:document.getElementById('mx-lb-count').textContent,r:(()=>{const r=document.getElementById('mx-lb-img').getBoundingClientRect();return [Math.round(r.width),Math.round(r.height)]})(),vw:innerWidth}));
  ok(f1.open&&f1.r[0]>=f1.vw-2,'full screen opens at slide '+f1.c+' size '+f1.r.join('x')+' in '+f1.vw);
  await frame.locator('#mx-lb-next').click();await page.waitForTimeout(150);await page.keyboard.press('ArrowRight');await page.waitForTimeout(150);
  ok(await ev(()=>/^5 \//.test(document.getElementById('mx-lb-count').textContent)),'next button and arrow key: '+await ev(()=>document.getElementById('mx-lb-count').textContent));
  await page.keyboard.press('Escape');await page.waitForTimeout(500);
  const f2=await ev(()=>({closed:document.getElementById('mx-lb').hidden,c:document.getElementById('mx-count').textContent}));
  ok(f2.closed&&/^5 \//.test(f2.c),'Escape closes and the strip follows: '+f2.c);
  await frame.locator('.mx-slide img').nth(1).click();await page.waitForTimeout(400);
  ok(await ev(()=>!document.getElementById('mx-lb').hidden),'tap on a slide opens full screen');
  await frame.locator('#mx-lb-close').click();await page.waitForTimeout(400);
  ok(await ev(()=>document.getElementById('mx-lb').hidden&&!document.documentElement.classList.contains('mx-lb-on')),'close button closes');}
  // downloads
  const DL=await ev(()=>[...document.querySelectorAll('.mx-pdf[data-dl]')].map(a=>a.dataset.dl));
  if(opts.dl){ for(const k of DL){
      const [dl]=await Promise.all([page.waitForEvent('download',{timeout:8000}).catch(()=>null), frame.locator('.mx-pdf[data-dl="'+k+'"]').click()]);
      let size=0; if(dl){const pth=await dl.path(); size=require('fs').statSync(pth).size; const head=require('fs').readFileSync(pth).slice(0,5).toString(); ok(head=='%PDF-','header button downloads '+dl.suggestedFilename()+' ('+size+' bytes)')} else ok(false,'download '+k) }
    const [dl2]=await Promise.all([page.waitForEvent('download',{timeout:8000}).catch(()=>null), frame.locator('.mx-dl').first().click()]); ok(!!dl2,'downloads list button works: '+(dl2&&dl2.suggestedFilename()));
  } else if(opts.framed&&DL.length){ await frame.locator('.mx-pdf[data-dl="'+DL[0]+'"]').click(); await page.waitForTimeout(500);
    ok(await ev(()=>!document.getElementById('mx-dl-hint').hidden && document.getElementById('mx-downloads').getBoundingClientRect().top<innerHeight),'in a frame the PDF button leads to the downloads block with the hint') }
  // 8 no sideways overflow
  const ov=await ev(()=>document.documentElement.scrollWidth-document.documentElement.clientWidth);ok(ov<=1,'no sideways overflow of the page ('+ov+')');
}
const MODE=process.argv[3]||'tab', ENGINE=process.argv[4]||'chrome';
(async()=>{
  const b=await chromium.launch(Object.assign(process.env.CHROME?{executablePath:process.env.CHROME}:{channel:'chrome'},{args:['--no-sandbox','--autoplay-policy=no-user-gesture-required']}));
  const errs=[];
  if(MODE=='tab')for(const [w,h,name] of [[1280,800,'desktop tab'],[390,780,'phone tab']]){
    const ctx=await b.newContext({viewport:{width:w,height:h},hasTouch:w<500,isMobile:w<500,acceptDownloads:true});const p=await ctx.newPage();
    p.on('pageerror',e=>errs.push(name+': '+e.message));p.on('console',m=>{if(m.type()=='error')errs.push(name+': '+m.text())});
    await p.goto('file://'+FILE);await p.waitForTimeout(1200);
    await suite(p.mainFrame(),p,name,{list:false,dl:true,shot:SHOTS+`/play_${w}.png`});await ctx.close();
  }
  if(MODE=='blob'||MODE=='srcdoc')for(const [w,h] of [[1280,800],[390,780]]){const mode=MODE;
    const ctx=await b.newContext({viewport:{width:w,height:h}});const p=await ctx.newPage();const name=`${mode} frame ${w} (${ENGINE})`;
    p.on('pageerror',e=>errs.push(name+': '+e.message));p.on('console',m=>{if(m.type()=='error')errs.push(name+': '+m.text())});
    await p.goto('file://'+TMP+'/host.html');
    await p.evaluate(([html,mode])=>{const f=document.getElementById('f');if(mode=='blob')f.src=URL.createObjectURL(new Blob([html],{type:'text/html'}));else f.srcdoc=html},[html,mode]);
    await p.waitForTimeout(3000);
    const fr=p.frames().find(f=>f!==p.mainFrame());
    await suite(fr,p,name,{framed:true,shot:SHOTS+`/frame_${mode}_${w}.png`});
    ok(await p.evaluate(()=>document.querySelector('h3').textContent=='HOST APP'&&!!document.getElementById('f')),'host page intact');
    await ctx.close();
  }
  if(MODE=='nojs')for(const [w,h] of [[1280,800],[390,780]]){
    const ctx=await b.newContext({viewport:{width:w,height:h},javaScriptEnabled:false});const p=await ctx.newPage();
    await p.goto('file://'+FILE);await p.waitForTimeout(1000);console.log('== scripts off '+w);
    for(const k of await p.evaluate(()=>[...document.querySelectorAll('.mx-doc')].map(h=>h.dataset.doc)))
      ok(await p.locator('#mx-doc-'+k+' h2, #mx-doc-'+k+' h1').first().isVisible(),k+' text renders with scripts off');
    const hasV=await p.evaluate(()=>!!document.getElementById('mx-v'));
    if(hasV){const vb=await p.locator('#mx-v').boundingBox();ok(vb&&vb.width>w*0.35&&vb.height>vb.width*0.5&&(await p.evaluate(()=>document.querySelectorAll('#mx-v track').length))==0,'video visible with scripts off, no tracks in it ('+(vb&&Math.round(vb.height))+')');
      await p.evaluate(()=>{const v=document.getElementById('mx-v');v.muted=true;return v.play().catch(()=>0)});await p.waitForTimeout(2000);
      ok(await p.evaluate(()=>document.getElementById('mx-v').currentTime>0.5),'video plays with scripts off (native controls, data-URI source)')}
    const si=await p.evaluate(()=>{const d=document.getElementById('mx-deck');return d?[...document.querySelectorAll('.mx-level')].indexOf(d.closest('.mx-level')):-1});
    if(si>=0){ok(await p.locator('.mx-slide img').first().isVisible(),'slides visible with scripts off');
    await p.locator('.mx-step').nth(si).click();await p.waitForTimeout(300);
    ok(await p.locator('label.mx-fs-lab').isVisible(),'full screen control visible with scripts off');
    await p.locator('label.mx-fs-lab').click();await p.waitForTimeout(400);
    const fs=await p.evaluate(()=>{const r=document.getElementById('mx-strip').getBoundingClientRect(),i=document.querySelector('.mx-slide img').getBoundingClientRect();return {sw:r.width,sh:r.height,iw:Math.round(i.width),vw:innerWidth,vh:innerHeight}});
    ok(fs.sw==fs.vw&&fs.sh==fs.vh&&fs.iw>=fs.vw-2,'scripts-off full screen fills the screen '+JSON.stringify(fs));
    await p.screenshot({path:SHOTS+`/nojs_fs_${w}.png`});
    await p.locator('label.mx-fs-x').click();await p.waitForTimeout(300);
    ok(!(await p.locator('#mx-fs-cb').isChecked()),'close returns to the page');}
    const nl=await p.locator('.mx-step').count();
    await p.locator('.mx-step').nth(nl-1).click();await p.waitForTimeout(300);
    const bb=await p.locator('#mx-l'+nl).boundingBox();ok(bb&&Math.abs(bb.y-(await p.locator('#mx-bar').boundingBox()).height-LAND)<6,'plain anchor jump works with scripts off ('+Math.round(bb.y)+')');
    await p.screenshot({path:SHOTS+`/nojs_${w}.png`});
    await ctx.close();
  }
  await b.close();
  console.log('console/page errors:',errs.length);[...new Set(errs)].slice(0,12).forEach(e=>console.log('   ',e));
  console.log('screenshots in '+SHOTS);console.log(fails?('FAILED '+fails):'ALL PASS');process.exit(fails?1:0);
})().catch(e=>{console.log('CRASH',String(e.message).split('\n')[0]);process.exit(2)});
