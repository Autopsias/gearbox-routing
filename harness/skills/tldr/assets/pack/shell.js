(function(){
'use strict';
var CFG=/*CFG*/{};
var d=document, $=function(id){return d.getElementById(id)};
d.documentElement.classList.add('mx-js');

/* older browsers: build the shadow roots that the parser did not */
Array.prototype.forEach.call(d.querySelectorAll('template[shadowrootmode]'),function(t){
  try{var h=t.parentNode; if(!h.shadowRoot){h.attachShadow({mode:'open'}).appendChild(t.content)} t.remove()}catch(e){}
});
function root(name){var h=$('mx-doc-'+name); return h&&h.shadowRoot}

var calm=window.matchMedia&&matchMedia('(prefers-reduced-motion: reduce)').matches;
function reveal(el,focusEl){
  if(!el)return;
  var p=el; while(p){ if(p.tagName==='DETAILS'&&!p.open)p.open=true; p=p.parentNode||p.host }
  var r=el.getBoundingClientRect(), far=Math.abs(r.top)>window.innerHeight*1.5;
  try{el.scrollIntoView({behavior:(calm||far)?'auto':'smooth',block:'start'})}catch(e){el.scrollIntoView(true)}
  var f=focusEl||el;
  try{ if(!f.hasAttribute('tabindex')&&!/^(A|BUTTON)$/.test(f.tagName))f.setAttribute('tabindex','-1'); f.focus({preventScroll:true}) }catch(e){}
}
function flash(el){ if(!el)return; el.classList.remove('mx-flash'); void el.offsetWidth; el.classList.add('mx-flash') }

/* ---- levels and the depth bar ---- */
var levels=Array.prototype.slice.call(d.querySelectorAll('.mx-level'));
var steps=Array.prototype.slice.call(d.querySelectorAll('.mx-step'));
var bar=$('mx-bar');
function goLevel(id){
  var s=$(id); if(!s)return;
  reveal(s, s.querySelector('.mx-anchor'));
  setTimeout(paint,60);
}
function paint(){
  var line=(bar?bar.getBoundingClientRect().bottom:0)+Math.min(160,window.innerHeight*.3), here=-1;
  levels.forEach(function(s,i){ if(s.getBoundingClientRect().top<=line)here=i });
  levels.forEach(function(s,i){
    var st=steps[i]; if(!st)return;
    var r=s.getBoundingClientRect(), p=0;
    if(i<here)p=100; else if(i===here)p=Math.max(0,Math.min(100,(line-r.top)/Math.max(1,r.height)*100));
    st.classList.toggle('is-here',i===here); st.classList.toggle('is-done',i<here);
    st.style.setProperty('--mx-p',p.toFixed(1)+'%');
    if(i===here)st.setAttribute('aria-current','step'); else st.removeAttribute('aria-current');
  });
}
var tick=false;
function onScroll(){ if(tick)return; tick=true; (window.requestAnimationFrame||setTimeout)(function(){tick=false;paint()}) }
window.addEventListener('scroll',onScroll,{passive:true}); window.addEventListener('resize',onScroll);
d.addEventListener('scroll',onScroll,{passive:true,capture:true});
paint();

/* every in-page link is handled here: plain #links do nothing, or worse, inside an app preview */
d.addEventListener('click',function(e){
  var a=e.target.closest&&e.target.closest('a[href^="#"]'); if(!a)return;
  if(a.classList.contains('mx-dl'))return;
  e.preventDefault();
  var id=a.getAttribute('data-go')||a.getAttribute('href').slice(1);
  if(a.hasAttribute('data-dl')){ download(a.getAttribute('data-dl')); return }
  if(a.classList.contains('mx-dl')){ return }
  if(/^mx-l\d$/.test(id)){ clearReturn(); goLevel(id) } else if($(id)) reveal($(id), $(id).querySelector('.mx-anchor'));
});
(CFG.docs||[]).forEach(function(n){
  var r=root(n); if(!r)return;
  r.addEventListener('click',function(e){
    var a=e.target.closest&&e.target.closest('a[href^="#"]'); if(!a)return;
    e.preventDefault(); var t=r.getElementById(a.getAttribute('href').slice(1)); if(t){reveal(t);flash(t)}
  });
});

/* ---- doors: from a point at one level to the same point one level down ---- */
var NAMES=CFG.names||{}, LVL=CFG.lvl||{};
var TOTAL=levels.length;
function ringsSvg(n){
  var s='<svg viewBox="0 0 26 26" aria-hidden="true">', c=13, step=(c-2)/TOTAL;
  for(var i=1;i<=n;i++){var r=c-1-(i-1)*step;
    s+='<circle cx="13" cy="13" r="'+r.toFixed(1)+'" fill="'+(i===n?'#FFF0E6':'none')+'" stroke="'+(i===n?'#FF5A00':'#C9C5BC')+'" stroke-width="1.3"/>'}
  return s+'</svg>';
}
function door(fromKey,toKey,target,label){
  var b=d.createElement('button'); b.type='button'; b.className='mx-door';
  b.innerHTML=ringsSvg(LVL[toKey])+'<span><span class="mx-door__t"></span><small></small></span><span class="mx-go" aria-hidden="true">↓</span>';
  b.querySelector('.mx-door__t').textContent='Go deeper on this, in '+NAMES[toKey];
  b.querySelector('small').textContent=label;
  b.addEventListener('click',function(){
    stack.push({el:b,from:fromKey}); showReturn();
    reveal(target); flash(target); setTimeout(paint,60);
  });
  return b;
}
var stack=[], ret=$('mx-return');
function showReturn(){ if(!ret)return; var top=stack[stack.length-1];
  d.documentElement.classList.toggle('mx-ret-on',!!top);
  if(!top){ret.hidden=true;return}
  $('mx-return-t').textContent='Back to '+NAMES[top.from]; ret.hidden=false }
function clearReturn(){ stack.length=0; showReturn() }
if(ret)ret.addEventListener('click',function(){
  var top=stack.pop(); showReturn(); if(!top)return;
  try{top.el.scrollIntoView({behavior:'auto',block:'center'})}catch(e){top.el.scrollIntoView()}
  try{top.el.focus({preventScroll:true})}catch(e){} flash(top.el); setTimeout(paint,60);
});

/* doors are resolved at build time: unit = the n-th CFG.units[level] element of a level ('h2': the door closes that section,
   anything else: the door goes at the end of that element); target = the idx-th h2 or h3 of the deeper level */
try{
  (CFG.doors||[]).forEach(function(o){
    var rf=root(o.frm), rt=root(o.to); if(!rf||!rt)return;
    var sel=(CFG.units||{})[o.frm]||'[data-claims]', us=rf.querySelectorAll(sel), u=us[o.unit], t=rt.querySelectorAll(o.tag)[o.idx]; if(!u||!t)return;
    var b=door(o.frm,o.to,t,o.label);
    if(sel==='h2'){ var nx=us[o.unit+1]; if(nx)nx.parentNode.insertBefore(b,nx); else u.parentNode.insertBefore(b,u.parentNode.lastElementChild) }
    else u.appendChild(b);
  });
}catch(e){}

/* ---- downloads: the PDFs sit in the page as data links; hand them to the browser as files ---- */
var framed=false; try{framed=window.self!==window.top}catch(e){framed=true}
var hint=$('mx-dl-hint'); if(hint&&framed)hint.hidden=false;
function blobOf(a){ if(a._u)return a._u; var b=atob(a.getAttribute('href').split(',')[1]), n=b.length, u=new Uint8Array(n); while(n--)u[n]=b.charCodeAt(n);
  return (a._u=URL.createObjectURL(new Blob([u],{type:'application/pdf'}))) }
Array.prototype.forEach.call(d.querySelectorAll('a.mx-dl'),function(a){
  a.addEventListener('click',function(){ try{a.href=blobOf(a)}catch(e){} if(hint&&framed)hint.hidden=false });
});
function download(k){ var a=$('mx-dl-'+k); if(!a)return;
  if(framed){ reveal($('mx-downloads'),$('mx-downloads').querySelector('.mx-anchor')); flash(a); if(hint)hint.hidden=false; return }
  a.click();
}

/* ---- the video: a native player that already works with scripts off; script adds blob playback and the voice choice ---- */
var v=$('mx-v'), help=$('mx-help'), vbar=$('mx-voice');
function toBlob(dataUrl,type){ var b=atob(dataUrl.split(',')[1]), n=b.length, u=new Uint8Array(n); while(n--)u[n]=b.charCodeAt(n); return URL.createObjectURL(new Blob([u],{type:type})) }
function vFail(){ if(help){help.hidden=false; help.textContent='The video cannot play on this device. Play the MP4 file sent with this pack instead: it opens in any video app.'} }
if(v){
  var srcEl=v.querySelector('source');
  if(srcEl){ srcEl.addEventListener('error',vFail);
    try{ if(window.Blob&&URL.createObjectURL){ srcEl.src=toBlob(srcEl.getAttribute('src'),'video/mp4'); v.load() } }catch(e){} }
  /* subtitles only where scripts run: subtitle tracks in the markup stop the iPhone file preview from playing the video */
  var tpl=$('mx-tracks'); if(tpl&&tpl.content){ Array.prototype.forEach.call(tpl.content.querySelectorAll('track'),function(t){ v.appendChild(t.cloneNode(true)) }) }
  var au=null;
  function sync(force){ if(au&&(force||Math.abs(au.currentTime-v.currentTime)>.25)){ try{au.currentTime=v.currentTime}catch(e){} } }
  function voice(k){
    if(au){au.pause()} 
    if(k==='en'){ au=null; v.muted=false }
    else { au=$('mx-voice-'+k); if(!au)return;
      if(!au._b){ try{au.src=toBlob(au.getAttribute('src'),'audio/mp4')}catch(e){} au._b=1; au.preload='auto' }
      v.muted=true; au.muted=false; au.playbackRate=v.playbackRate; sync(true); if(!v.paused)au.play().catch(function(){}) }
    Array.prototype.forEach.call(vbar.querySelectorAll('button'),function(b){b.setAttribute('aria-pressed',String(b.getAttribute('data-voice')===k))});
    /* captions follow the voice when they are on */
    var tt=v.textTracks, on=false, i; for(i=0;i<tt.length;i++)if(tt[i].mode==='showing')on=true;
    if(on)for(i=0;i<tt.length;i++)tt[i].mode=tt[i].language===k?'showing':'disabled';
  }
  if(vbar&&vbar.querySelectorAll('button').length>1){ vbar.hidden=false;
    vbar.addEventListener('click',function(e){ var b=e.target.closest&&e.target.closest('button'); if(b)voice(b.getAttribute('data-voice')) }) }
  v.addEventListener('play',function(){ if(au){sync(true);au.play().catch(function(){})} });
  v.addEventListener('playing',function(){ if(au&&au.paused){sync(true);au.play().catch(function(){})} });
  v.addEventListener('pause',function(){ if(au)au.pause() });
  v.addEventListener('waiting',function(){ if(au)au.pause() });
  v.addEventListener('ended',function(){ if(au)au.pause() });
  v.addEventListener('seeked',function(){ sync(true) });
  v.addEventListener('timeupdate',function(){ sync(false) });
  v.addEventListener('ratechange',function(){ if(au)au.playbackRate=v.playbackRate });
  /* the player's own mute button acts on the chosen voice */
  v.addEventListener('volumechange',function(){ if(au&&!v.muted){ v.muted=true; au.muted=!au.muted } if(au)au.volume=v.volume });
}
/* slide strip: arrows and counter */
var strip=$('mx-strip'), nav=$('mx-strip-nav');
if(strip&&nav){ nav.hidden=false;
  var slidesEl=strip.querySelectorAll('.mx-slide'), cur=0;
  function at(){ var c=strip.getBoundingClientRect(), mid=c.left+c.width/2, best=0, bd=1e9;
    Array.prototype.forEach.call(slidesEl,function(s,i){var r=s.getBoundingClientRect(), dd=Math.abs(r.left+r.width/2-mid); if(dd<bd){bd=dd;best=i}}); return best }
  function show(i){ i=Math.max(0,Math.min(slidesEl.length-1,i)); var s=slidesEl[i];
    strip.scrollTo({left:s.offsetLeft-(strip.clientWidth-s.clientWidth)/2,behavior:calm?'auto':'smooth'}) }
  function upd(){ cur=at(); $('mx-count').textContent=(cur+1)+' / '+slidesEl.length; $('mx-prev').disabled=cur===0; $('mx-next').disabled=cur===slidesEl.length-1 }
  $('mx-prev').addEventListener('click',function(){show(at()-1)}); $('mx-next').addEventListener('click',function(){show(at()+1)});
  strip.addEventListener('scroll',function(){(window.requestAnimationFrame||setTimeout)(upd)},{passive:true}); upd();
  /* full screen viewer: real full screen where the browser allows it, otherwise a layer over the whole page or preview */
  var lb=$('mx-lb'), lbImg=$('mx-lb-img'), li=0, lastFocus=null;
  function lbShow(i){ li=Math.max(0,Math.min(slidesEl.length-1,i)); var im=slidesEl[li].querySelector('img');
    lbImg.src=im.src; lbImg.alt=im.alt; $('mx-lb-count').textContent=(li+1)+' / '+slidesEl.length;
    $('mx-lb-prev').disabled=li===0; $('mx-lb-next').disabled=li===slidesEl.length-1 }
  function lbOpen(i){ lastFocus=d.activeElement; lbShow(i); lb.hidden=false; d.documentElement.classList.add('mx-lb-on');
    try{ if(d.fullscreenEnabled&&lb.requestFullscreen) lb.requestFullscreen().catch(function(){}); else if(d.webkitFullscreenEnabled&&lb.webkitRequestFullscreen) lb.webkitRequestFullscreen() }catch(e){}
    $('mx-lb-close').focus() }
  function lbClose(){ if(lb.hidden)return; lb.hidden=true; d.documentElement.classList.remove('mx-lb-on');
    try{ if(d.fullscreenElement) d.exitFullscreen().catch(function(){}); else if(d.webkitFullscreenElement) d.webkitExitFullscreen() }catch(e){}
    show(li); if(lastFocus&&lastFocus.focus)try{lastFocus.focus({preventScroll:true})}catch(e){} }
  d.addEventListener('fullscreenchange',function(){ if(!d.fullscreenElement&&!lb.hidden)lbClose() });
  $('mx-fs-open').addEventListener('click',function(){lbOpen(at())});
  Array.prototype.forEach.call(slidesEl,function(s,i){ s.querySelector('img').addEventListener('click',function(){lbOpen(i)}) });
  $('mx-lb-close').addEventListener('click',lbClose);
  $('mx-lb-prev').addEventListener('click',function(){lbShow(li-1)}); $('mx-lb-next').addEventListener('click',function(){lbShow(li+1)});
  lb.addEventListener('keydown',function(e){
    if(e.key==='Escape'){lbClose();e.preventDefault()} else if(e.key==='ArrowRight'||e.key===' '||e.key==='PageDown'){lbShow(li+1);e.preventDefault()}
    else if(e.key==='ArrowLeft'||e.key==='PageUp'){lbShow(li-1);e.preventDefault()}
    else if(e.key==='Tab'){ var f=[$('mx-lb-close'),$('mx-lb-prev'),$('mx-lb-next')].filter(function(b){return !b.disabled}), k=f.indexOf(d.activeElement);
      e.preventDefault(); f[(k+(e.shiftKey?f.length-1:1))%f.length].focus() } });
  var sx=null,sy=0; $('mx-lb-stage').addEventListener('touchstart',function(e){sx=e.touches[0].clientX;sy=e.touches[0].clientY},{passive:true});
  $('mx-lb-stage').addEventListener('touchend',function(e){ if(sx===null)return; var dx=e.changedTouches[0].clientX-sx, dy=e.changedTouches[0].clientY-sy; sx=null;
    if(Math.abs(dx)>40&&Math.abs(dx)>Math.abs(dy)) lbShow(li+(dx<0?1:-1)) });
  $('mx-lb-stage').addEventListener('click',function(e){ if(e.target===this) lbClose() });
  strip.addEventListener('keydown',function(e){ if(e.key==='ArrowRight'){show(at()+1);e.preventDefault()} else if(e.key==='ArrowLeft'){show(at()-1);e.preventDefault()} });
}
})();
