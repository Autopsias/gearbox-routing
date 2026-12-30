/* lesson-video runtime: deterministic timeline. window.setT(seconds) draws one exact frame.
   Needs window.TIMING (written by lv.py narrate into timing.js). No CSS animations, no timers. */
(function(){
const T=window.TIMING||{duration:10,scenes:[],captions:[]};
const clamp=(x,a=0,b=1)=>Math.min(b,Math.max(a,x));
const E={out:t=>1-Math.pow(1-t,3),inout:t=>t<.5?4*t*t*t:1-Math.pow(-2*t+2,3)/2,
  back:t=>{const c=1.70158;return 1+(c+1)*Math.pow(t-1,3)+c*Math.pow(t-1,2)},lin:t=>t};
const SCENE_IN=.4, SCENE_OUT=.3, DEFAULT_DUR={focus:.6,up:.7,fade:.6,pop:.6,left:.7,wipe:.8,grow:1.6,count:1.6,strike:.5,mark:.6,draw:1};
const scenes=[...document.querySelectorAll('.ds-scene')].map(el=>{
  const id=el.dataset.scene, sc=T.scenes.find(s=>s.id===id);
  if(!sc) console.warn('no timing for scene',id);
  if(!el.querySelector(':scope>.ds-stage')){const st=document.createElement('div');st.className='ds-stage';while(el.firstChild)st.appendChild(el.firstChild);el.appendChild(st)}
  return {el,id,sc:sc||{start:0,end:0,cues:{}},stage:el.querySelector(':scope>.ds-stage')};
});
// motif strips: a theme's extra CSS declares them with --lv-strip (selector), --lv-strip-tokens (colour variables, in order) and --lv-mark-strip (classes of the strip in the brand mark)
const css=n=>getComputedStyle(document.documentElement).getPropertyValue(n).trim().replace(/^["']|["']$/g,'');
const STRIP=css('--lv-strip'), TOKENS=css('--lv-strip-tokens').split(/\s+/).filter(Boolean), MARK_STRIP=css('--lv-mark-strip');
const fillStrip=b=>{if(!b.children.length)TOKENS.forEach(t=>{const s=document.createElement('span');s.style.background=`var(${t})`;b.appendChild(s)})};
if(STRIP)document.querySelectorAll(STRIP).forEach(fillStrip);
// brand + captions + progress chrome
if(!document.querySelector('.ds-brand')&&window.LV_BRAND){const b=document.createElement('div');b.className='ds-brand';
  b.innerHTML=`<span>${window.LV_BRAND}</span>`+(MARK_STRIP?`<div class="${MARK_STRIP}"></div>`:'');document.body.appendChild(b);if(MARK_STRIP)fillStrip(b.lastChild)}
const cap=document.createElement('div');cap.className='ds-cap';cap.innerHTML='<span></span>';document.body.appendChild(cap);
const prog=document.createElement('div');prog.className='ds-prog';document.body.appendChild(prog);
(T.chapters||[]).forEach(c=>{if(c.start<.5)return;const k=document.createElement('div');k.className='ds-tick';k.style.left=(c.start/T.duration*innerWidth)+'px';document.body.appendChild(k)});
// figures: the frame takes the image's aspect ratio; Ken Burns on img[data-kb="from to"] across its scene
document.querySelectorAll('.ds-frame img').forEach(img=>{const fit=()=>{if(img.naturalWidth)img.closest('.ds-frame').style.aspectRatio=img.naturalWidth+'/'+img.naturalHeight};
  img.complete?fit():img.addEventListener('load',fit)});

// resolve a time spec: "@cue", "@cue+0.4", "+1.2" (from scene start), "end-1" (from scene end), "" (auto stagger)
function when(spec,s,auto){
  if(spec==null||spec==='')return s.sc.start+auto;
  let m=spec.match(/^@([\w-]+)([+-][\d.]+)?$/);
  if(m){const c=s.sc.cues&&s.sc.cues[m[1]];if(c==null){bad.push(`scene ${s.id}: unknown cue @${m[1]}`);return s.sc.start}return c+(+m[2]||0)}
  m=spec.match(/^end([+-][\d.]+)?$/);if(m)return s.sc.end+(+m[1]||0);
  return s.sc.start+parseFloat(spec);
}
const bad=[], items=[];
scenes.forEach(s=>{let n=0;
  s.el.querySelectorAll('[data-anim],[data-in]').forEach(el=>{
    const anim=el.dataset.anim||'up', auto=.35+(n++)*.15;
    const t0=when(el.dataset.in,s,auto), dur=+(el.dataset.dur||(anim==='type'?Math.max(.6,el.textContent.length*.03):DEFAULT_DUR[anim]||.7));
    const out=el.dataset.out?when(el.dataset.out,s,0):null, dim=el.dataset.dim?when(el.dataset.dim,s,0):null;
    const it={el,s,anim,t0,dur,out,dim,text:el.textContent};
    if(anim==='count'){it.to=+el.dataset.to;it.from=+(el.dataset.from||0);it.dec=+(el.dataset.dec||0);it.pre=el.dataset.prefix||'';it.suf=el.dataset.suffix||''}
    if(anim==='grow'){it.h=parseFloat(el.style.height)||el.getBoundingClientRect().height}
    if(anim==='draw'&&el.getTotalLength){it.len=el.getTotalLength();el.style.strokeDasharray=it.len}
    items.push(it);
  });
  // steps with data-focus: each step dims when the next one arrives
  s.el.querySelectorAll('.ds-steps[data-focus] > .ds-step').forEach((st,i,all)=>{const nx=all[i+1];
    const a=items.find(x=>x.el===st), b=nx&&items.find(x=>x.el===nx);if(a&&b&&a.dim==null)a.dim=b.t0});
});

// movers: data-path="time x [y]; time x [y]" (times as in data-in) moves a drawing along the scene in step with the timeline.
// data-face="right|left" says where the drawing's front points; the runtime turns it to face its way of travel, so a car never drives backwards.
const movers=[];
scenes.forEach(s=>s.el.querySelectorAll('[data-path]').forEach(el=>{
  const kf=el.dataset.path.split(';').map(p=>p.trim()).filter(Boolean).map(p=>{const [t,x,y]=p.split(/\s+/);return [when(t,s,0),+x,+(y||0)]});
  const face=el.dataset.face==='left'?-1:el.dataset.face==='right'?1:0;
  // heading per keyframe: the way of the move that ends there; a stop keeps the last heading; before the first move, the drawing stays as drawn
  const dirs=kf.map((k,i)=>i&&Math.abs(k[1]-kf[i-1][1])>1?Math.sign(k[1]-kf[i-1][1]):0);
  let last=face||1;for(let i=0;i<dirs.length;i++){if(dirs[i])last=dirs[i];else dirs[i]=last}
  el.style.transformOrigin='50% 50%';movers.push({el,s,kf,face,dirs});
}));
function moverAt(m,t){const k=m.kf;if(t<=k[0][0])return [k[0][1],k[0][2],m.dirs[0]];
  for(let i=1;i<k.length;i++)if(t<k[i][0]){const e=E.inout(clamp((t-k[i-1][0])/Math.max(.001,k[i][0]-k[i-1][0])));
    return [k[i-1][1]+(k[i][1]-k[i-1][1])*e,k[i-1][2]+(k[i][2]-k[i-1][2])*e,m.dirs[i]]}
  const z=k[k.length-1];return [z[1],z[2],m.dirs[k.length-1]]}
function drawMover(m,t){const [x,y,d]=moverAt(m,t);m.el.style.transform=`translate(${x}px,${y}px) scaleX(${m.face?d*m.face:1})`}

function draw(it,t){
  const p=clamp((t-it.t0)/it.dur), e=E.out(p), st=it.el.style;
  let op=1, tf='';
  switch(it.anim){
    case 'up':op=e;tf=`translateY(${(1-e)*30}px)`;break;
    case 'left':op=e;tf=`translateX(${(1-e)*-50}px)`;break;
    case 'fade':op=e;break;
    case 'pop':op=clamp(p*2.5);tf=`scale(${.86+.14*E.back(p)})`;break;
    case 'wipe':tf=`scaleX(${E.inout(p)})`;break;
    case 'grow':st.height=(it.h*E.inout(p))+'px';op=p>0?1:0;break; // real height, so labels above ride the bar
    case 'count':{op=clamp(p*4);const v=it.from+(it.to-it.from)*E.out(p);it.el.textContent=it.pre+v.toFixed(it.dec)+it.suf;break}
    case 'strike':st.setProperty('--s',E.inout(p));break;
    case 'mark':st.setProperty('--m',E.inout(p));break;
    case 'draw':st.strokeDashoffset=it.len*(1-E.inout(p));break;
    case 'focus':op=E.out(p);tf=`scale(${1.15-.15*E.out(p)})`;st.setProperty('--dim',.38*E.out(p));break;
    case 'type':{const n=Math.round(it.text.length*p);it.el.textContent=it.text.slice(0,n);op=t>=it.t0?1:0;
      if(p<1&&t>=it.t0){const c=document.createElement('span');c.className='ds-caret';it.el.appendChild(c)}break}
  }
  if(it.dim!=null)op*=1-.62*E.out(clamp((t-it.dim)/.5));
  if(it.out!=null)op*=1-E.out(clamp((t-it.out)/.4));
  st.opacity=op;st.transform=tf;it.el.toggleAttribute('data-lvp',p>0&&p<1);
}

window.setT=function(t){
  scenes.forEach((s,i)=>{const {start,end}=s.sc, first=i===0, last=i===scenes.length-1;
    const a=first?1:E.out(clamp((t-start)/SCENE_IN)), b=last?1:1-E.inout(clamp((t-(end-SCENE_OUT))/SCENE_OUT));
    const vis=t>=start-.001&&(t<end||last);
    s.el.style.opacity=vis?Math.min(a,b):0;s.el.style.visibility=vis?'visible':'hidden';
    const span=Math.max(.1,end-start), k=clamp((t-start)/span);
    s.stage.style.transform=`translateY(${(1-a)*24}px) scale(${1+.018*k})`; // slow drift keeps frames alive
    s.el.querySelectorAll('[data-kb]').forEach(z=>{const [f,to]=z.dataset.kb.split(/\s+/).map(Number);z.style.transform=`scale(${f+(to-f)*E.inout(k)})`});
  });
  items.forEach(it=>draw(it,t));movers.forEach(m=>drawMover(m,t));
  const c=window.LV_CAPTIONS===false?null:(T.captions||[]).find(c=>t>=c.start&&t<c.end);
  cap.firstChild.textContent=c?c.text:'';cap.style.opacity=c?1:0;
  prog.style.width=(clamp(t/T.duration)*innerWidth)+'px';
};

// ---- QA hooks used by lv.py lint ----
function effOpacity(el){let o=1;for(let e=el;e&&e!==document.body;e=e.parentElement){const cs=getComputedStyle(e);o*=+cs.opacity;if(cs.visibility==='hidden')return 0}return o}
function textLeaves(root){return [...root.querySelectorAll('*')].filter(e=>[...e.childNodes].some(n=>n.nodeType===3&&n.textContent.trim()))}
function label(el){return (el.className?'.'+String(el.className).split(' ')[0]:el.tagName)+' "'+el.textContent.trim().slice(0,40)+'"'}
window.LV={T,scenes:scenes.map(s=>({id:s.id,...s.sc})),errors:bad,
  schedule:()=>items.map(it=>({scene:it.s.id,anim:it.anim,t0:+it.t0.toFixed(2),end:+(it.t0+it.dur).toFixed(2),text:it.text.trim().slice(0,60)})),
  lint(t){
    window.setT(t);const issues=[], W=innerWidth, H=innerHeight, cs=getComputedStyle(document.documentElement);
    const px=v=>parseFloat(cs.getPropertyValue(v)), safe={l:80,r:W-80,t:60,b:H-px('--cap-zone')+30};
    const s=scenes.find(s=>getComputedStyle(s.el).visibility==='visible'&&+s.el.style.opacity>.5);if(!s)return issues;
    const add=(kind,el,detail)=>issues.push({t:+t.toFixed(2),scene:s.id,kind,el:el?label(el):'',detail});
    // overflow: measured with every transform switched off, so entrance motion is not mistaken for overflow
    const off=document.createElement('style');off.textContent='.ds-scene *{transform:none!important}';document.head.appendChild(off);
    const boxes=[s.stage,...s.el.querySelectorAll('.ds-card,.ds-panel,.ds-prompt,.ds-bars,.ds-cards,.ds-steps,.ds-vs')];
    boxes.forEach(el=>{if(el.scrollHeight>el.clientHeight+4)add('overflow-y',el,`content ${el.scrollHeight}px tall, box ${el.clientHeight}px`)});
    textLeaves(s.el).forEach(el=>{const fs=parseFloat(getComputedStyle(el).fontSize);
      if(getComputedStyle(el).display!=='inline'&&el.scrollWidth>el.clientWidth+.2*fs)add('overflow-x',el,`${el.scrollWidth}>${el.clientWidth}`)});
    off.remove();window.setT(t);
    const leaves=textLeaves(s.el).filter(e=>effOpacity(e)>.05&&!e.closest('[data-lvp]'));
    const rects=leaves.flatMap(e=>{const r=document.createRange();r.selectNodeContents(e);return [...r.getClientRects()].filter(x=>x.width>1).map(x=>[e,x])});
    rects.forEach(([e,r])=>{
      if(r.width&&(r.left<safe.l||r.right>safe.r||r.top<safe.t||r.bottom>safe.b)&&!e.closest('[data-bleed]'))add('outside-safe-area',e,`${Math.round(r.left)},${Math.round(r.top)},${Math.round(r.right)},${Math.round(r.bottom)}`);
      const fs=parseFloat(getComputedStyle(e).fontSize);if(fs<24)add('tiny-text',e,fs+'px (min 24)')});
    for(let i=0;i<rects.length;i++)for(let j=i+1;j<rects.length;j++){const [a,ra]=rects[i],[b,rb]=rects[j];
      if(a===b||a.contains(b)||b.contains(a))continue;
      const ix=Math.max(0,Math.min(ra.right,rb.right)-Math.max(ra.left,rb.left)), iy=Math.max(0,Math.min(ra.bottom,rb.bottom)-Math.max(ra.top,rb.top));
      const fs=Math.min(parseFloat(getComputedStyle(a).fontSize),parseFloat(getComputedStyle(b).fontSize));
      if(ix>.2*fs&&iy>.3*fs)add('text-collision',a,'with '+label(b))}
    s.el.querySelectorAll('img').forEach(img=>{
      if(!img.complete||!img.naturalWidth){add('image-missing',img,img.getAttribute('src'));return}
      const r=img.getBoundingClientRect(), svg=/\.svg($|\?)/i.test(img.src), fill=Math.min(r.width/img.naturalWidth,r.height/img.naturalHeight);
      if(!svg&&fill>1.25)add('image-upscaled',img,`${img.naturalWidth}x${img.naturalHeight} shown ${fill.toFixed(1)}x larger; find a bigger original`);
      const fig=img.closest('.ds-figure');if(fig&&!fig.querySelector('.ds-credit'))add('image-no-credit',img,img.getAttribute('src'))});
    const cr=cap.firstChild.getBoundingClientRect();
    if(cap.firstChild.textContent){if(cr.height>2*parseFloat(cs.getPropertyValue('--t-cap'))*1.35+30)add('caption-3-lines',null,cap.firstChild.textContent);
      rects.forEach(([e,r])=>{if(r.bottom>cr.top&&r.top<cr.bottom&&r.right>cr.left&&r.left<cr.right)add('caption-covers-content',e,'')})}
    return issues;
  },
  // every value a chart plots, measured where the layout draws it (lv.py lint compares it with data-v: MODERN.md, charts).
  // A chart declares data-scale="min max"; a mark declares data-v (a band: "from to"); a line chart's svg points also need data-y="y-of-min y-of-max" in svg units.
  // shortcut: vertical ds-bars are not checked (no axis box to measure against); add them when a kit chart uses one.
  plots(){
    const out=[], lab=e=>'.'+(e.getAttribute('class')||e.tagName).split(' ')[0]+(e.dataset.v!=null?` v=${e.dataset.v}`:'');
    scenes.forEach(s=>s.el.querySelectorAll('.ds-hbars,.ds-scale,.ds-linechart,[data-scale]').forEach(ch=>{
      const name=lab(ch), sc=(ch.dataset.scale||'').trim().split(/\s+/).map(Number), marks=[...ch.querySelectorAll('.ds-fill,.ds-dot,.ds-band,.ds-pt,[data-v]')];
      if(sc.length!==2||sc.some(isNaN)||sc[0]===sc[1]){if(marks.length)out.push({scene:s.id,chart:name,problem:'no data-scale="min max" on the chart'});return}
      const axis=ch.querySelector('.ds-axis'), y=(ch.dataset.y||'').trim().split(/\s+/).map(Number);
      marks.forEach(el=>{const v=(el.dataset.v||'').trim().split(/\s+/).filter(Boolean).map(Number), at={scene:s.id,chart:name,el:lab(el)};
        if(!v.length||v.some(isNaN)){out.push({...at,problem:'a plotted mark has no data-v'});return}
        let pos;
        if(el.hasAttribute('cy')){if(y.length!==2||y.some(isNaN)){out.push({...at,problem:'no data-y="y-of-min y-of-max" on the chart'});return}pos=[(y[0]-el.cy.baseVal.value)/(y[0]-y[1])]}
        else if(el.classList.contains('ds-fill'))pos=[el.offsetWidth/el.parentElement.clientWidth];
        else if(axis){const x0=axis.offsetLeft, w=axis.offsetWidth;pos=v.length===2?[(el.offsetLeft-x0)/w,(el.offsetLeft+el.offsetWidth-x0)/w]:[(el.offsetLeft+el.offsetWidth/2-x0)/w]}
        else{out.push({...at,problem:'no ds-axis to measure against'});return}
        out.push({...at,v,pos,min:sc[0],max:sc[1]})})}));
    return out;
  },
  // motion check over each whole scene at 10 frames per second (lv.py lint calls it once)
  motion(){
    const issues=[], seen=new Set(), add=(s,kind,detail,t,key)=>{if(seen.has(key))return;seen.add(key);issues.push({scene:s.id,kind,el:'',detail,t:+t.toFixed(2)})};
    const area=r=>Math.max(0,r.width)*Math.max(0,r.height);
    const hit=(a,b)=>area({width:Math.min(a.right,b.right)-Math.max(a.left,b.left),height:Math.min(a.bottom,b.bottom)-Math.max(a.top,b.top)});
    const depth=e=>+(e.closest('[data-depth]')||{dataset:{depth:0}}).dataset.depth;
    movers.forEach(m=>{if(!m.face&&m.kf.some((k,i)=>i&&Math.abs(k[1]-m.kf[i-1][1])>1))add(m.s,'mover-no-face','a drawing moves sideways without data-face="right|left": its front may point backwards',m.s.sc.start,'nf'+m.s.id+movers.indexOf(m))});
    scenes.forEach(s=>{const {start,end}=s.sc;if(end<=start)return;
      const ms=movers.filter(m=>m.s===s), solids=[...s.el.querySelectorAll('[data-solid]')]; const since={};
      for(let t=start+.05;t<end;t+=.1){window.setT(t);
        // passes-through: a mover and a solid drawing on the same depth layer overlap (a nearer layer, data-depth, may pass in front)
        ms.forEach((m,i)=>{const r=m.el.getBoundingClientRect(), dm=depth(m.el);
          // clipped: a box inside the frame cuts the mover off, so it vanishes mid-frame instead of at the frame edge
          for(let a=m.el.parentElement;a&&a!==s.el;a=a.parentElement){if(getComputedStyle(a).overflow==='visible')continue;const ra=a.getBoundingClientRect();
            if(effOpacity(m.el)>.2&&((r.left<ra.left-2&&ra.left>4&&r.right>ra.left)||(r.right>ra.right+2&&ra.right<innerWidth-4&&r.left<ra.right)))add(s,'clipped-mover',`moving drawing ${i+1} is cut off by a box edge inside the frame; let it run to the frame edge (overflow: visible)`,t,`cm${s.id}${i}`);break}
          solids.forEach((o,j)=>{if(m.el.contains(o)||effOpacity(o)<.2||effOpacity(m.el)<.2||depth(o)!==dm)return;const ro=o.getBoundingClientRect();
            if(hit(r,ro)>.08*Math.min(area(r),area(ro)))add(s,'passes-through',`moving drawing ${i+1} overlaps ${o.dataset.solid||'a solid drawing'} on the same layer`,t,`pt${s.id}${i}-${j}`)})});
        // half-built: a bar's label is on screen while its bar or number is not
        s.el.querySelectorAll('.ds-barcol').forEach((c,j)=>{const lab=c.querySelector('.ds-label'), bar=c.querySelector('.ds-bar'), num=c.querySelector('.ds-num');
          const k=`hb${s.id}${j}`, alone=lab&&effOpacity(lab)>.5&&((bar&&(effOpacity(bar)<.05||bar.getBoundingClientRect().height<2))||(num&&effOpacity(num)<.05))&&t-start>SCENE_IN+.2;
          if(!alone){delete since[k];return}
          if(since[k]==null)since[k]=t;
          if(t-since[k]>=1)add(s,'half-built',`label "${lab.textContent.trim()}" shows for 1s or more before its bar or number; give the label the bar's data-in`,since[k],k)});
      }
      // static tail: nothing new appears or moves for the last stretch of a scene
      const lastItem=Math.max(start,...items.filter(it=>it.s===s).map(it=>Math.max(it.t0+it.dur,it.out!=null?it.out+.4:0))), lastMove=Math.max(start,...ms.map(m=>m.kf[m.kf.length-1][0]));
      const still=end-Math.max(lastItem,lastMove);
      if(still>6)add(s,'static-tail',`nothing new for the last ${still.toFixed(1)}s of the scene; reveal or move something on a later cue`,end,'st'+s.id);
    });
    window.setT(0);return issues;
  }};
window.setT(0);
})();
