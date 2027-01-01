// The live picture of a sync: a scope that shows two cameras' sound locking
// together, and a map of every clip. Everything drawn comes from the engine's
// own measurements (engine/live.py) or from the finished sequence.
(() => {
'use strict';
const INK={panel:'#1d1d1d',line:'#424242',idle:'#3a3a3a',blue:'#2e6bdf',playhead:'#388bf1',pale:'#a4ccfe',
  video:'#00425c',audio:'#2a5507',mango:'#7e3305',text:'#ffffff',muted:'#a0a0a0'};
const ease=t=>t<=0?0:t>=1?1:1-Math.pow(1-t,3);
const still=()=>window.matchMedia('(prefers-reduced-motion: reduce)').matches;
const digits=text=>Array.from(text||'',c=>parseInt(c,36)/35);
// Steady loud sound would draw as a solid block; stretch it so its shape shows.
const relief=text=>{const v=digits(text),low=v.slice().sort((a,b)=>a-b)[Math.floor(v.length*.05)]*.85,top=Math.max(...v)||1;
  return v.map(x=>Math.max(.03,(x-low)/(top-low||1)));};
const stem=name=>String(name).replace(/\.[^.]+$/,'');

// Time → 0..1. Hours without any clip shrink to a sliver so the clips stay visible.
function squeeze(clips) {
  const spans=clips.map(c=>[c.start,c.start+c.len]).sort((a,b)=>a[0]-b[0]), runs=[];
  for(const [a,b] of spans) {
    const last=runs[runs.length-1];
    if(last&&a<=last[1]+1)last[1]=Math.max(last[1],b); else runs.push([a,b]);
  }
  if(!runs.length)return ()=>0;
  const total=runs.reduce((n,r)=>n+r[1]-r[0],0)||1;
  const gaps=runs.slice(1).map((r,i)=>Math.min(r[0]-runs[i][1],total*.35/runs.length));
  const whole=total+gaps.reduce((n,g)=>n+g,0);
  let at=0;const table=runs.map((r,i)=>{const row=[r[0],r[1],at];at+=r[1]-r[0]+(gaps[i]||0);return row;});
  return t=>{
    let lo=0,hi=table.length-1;
    while(lo<hi){const mid=(lo+hi+1)>>1;if(table[mid][0]<=t)lo=mid;else hi=mid-1;}
    const [a,b,base]=table[lo];
    return (base+Math.max(0,Math.min(b,t)-a))/whole;
  };
}

function create({scope,map,names,tip}) {
  let cameras=[],clips=[],locks=[],reel=[],show=null,shifts=null,tape=[],reading='',links=[];
  let mode='idle',final=false,raf=0,moveAt=0,onPick=null,hover=-1;
  let count={read:0,total:0,locked:0};

  function fit(canvas) {
    const box=canvas.getBoundingClientRect(),ratio=Math.min(2,window.devicePixelRatio||1);
    const w=Math.round(box.width*ratio),h=Math.round(box.height*ratio);
    if(canvas.width!==w||canvas.height!==h){canvas.width=w;canvas.height=h;}
    const g=canvas.getContext('2d');g.setTransform(ratio,0,0,ratio,0,0);g.clearRect(0,0,box.width,box.height);
    return {g,w:box.width,h:box.height};
  }
  function layout(animate) {
    const x=squeeze(clips),now=performance.now();
    for(const c of clips) {
      const a=x(c.start),b=x(c.start+c.len);
      c.from=animate&&c.to?c.to:[a,b];c.to=[a,b];
    }
    moveAt=animate&&!still()?now:-1e9;
  }
  function lanes(list) {
    cameras=list;
    names.replaceChildren(...list.map(name=>{
      const row=document.createElement('div');row.className='folder-track';
      const label=document.createElement('span');label.className='folder-track-name';label.textContent=name;label.title=name;
      row.appendChild(label);return row;
    }));
    names.parentElement.style.setProperty('--lane',(list.length>12?15:list.length>8?18:24)+'px');
    names.parentElement.style.setProperty('--lanes',list.length);
  }
  function publish() {
    map.dataset.clips=clips.length;
    map.dataset.aligned=clips.filter(c=>c.state==='aligned').length;
    map.dataset.review=clips.filter(c=>c.state==='review').length;
    map.dataset.alone=clips.filter(c=>c.state==='alone').length;
  }
  function wake() {if(!raf)raf=requestAnimationFrame(frame);}

  function drawMap(now) {
    const {g,w,h}=fit(map);if(!w||!cameras.length)return false;
    const row=h/cameras.length,t=ease((now-moveAt)/1100);let busy=t<1;
    for(let i=0;i<cameras.length;i++){g.fillStyle=INK.panel;g.fillRect(0,i*row+1,w,row-2);}
    const spot=c=>{
      const a=c.from[0]+(c.to[0]-c.from[0])*t,b=c.from[1]+(c.to[1]-c.from[1])*t;
      return [a*w,Math.max(1.5,(b-a)*w-(((b-a)*w>5)?1:0))];
    };
    // Orange is the only colour that asks for something: it goes on top, at least three pixels wide.
    const order=[...clips.entries()].sort((a,b)=>(a[1].state==='review')-(b[1].state==='review'));
    for(const [i,c] of order) {
      const [x,width]=spot(c),len=c.state==='review'?Math.max(3,width):width,y=c.cam*row+2,tall=row-4;
      const sure=c.state==='aligned';
      g.fillStyle=sure?(c.audio?INK.audio:INK.video):c.state==='review'?INK.mango:c.state==='different'?INK.pale:INK.idle;
      g.globalAlpha=c.state==='wait'?.5:1;
      g.fillRect(x,y,len,tall);
      if(c.wave&&len>10) {
        g.fillStyle=sure?INK.pale:INK.muted;g.globalAlpha=sure?.75:.45;
        const n=Math.min(c.wave.length,Math.floor(len/2));
        for(let k=0;k<n;k++){const v=c.wave[Math.floor(k*c.wave.length/n)]*(tall-4);g.fillRect(x+1+k*(len-2)/n,y+tall-2-v,1,v);}
      } else if(sure&&!final){g.fillStyle=c.audio?INK.audio:INK.playhead;g.globalAlpha=.9;g.fillRect(x,y,len,2);}
      const lit=1-(now-(c.flash||-1e9))/700;
      if(lit>0&&lit<=1){g.globalAlpha=lit;g.fillStyle=INK.pale;g.fillRect(x-1,y-1,len+2,tall+2);busy=true;}
      if(i===hover){g.globalAlpha=1;g.strokeStyle=INK.text;g.lineWidth=1.5;g.strokeRect(x-.5,y-.5,len+1,tall+1);}
      g.globalAlpha=1;
    }
    links=links.filter(l=>now-l.at<900);
    for(const l of links) {
      const a=clips[l.a],b=clips[l.b];if(!a||!b)continue;
      const [xa,la]=spot(a),[xb,lb]=spot(b);
      const x=(Math.max(xa,xb)+Math.min(xa+la,xb+lb))/2;
      g.globalAlpha=1-(now-l.at)/900;g.strokeStyle=INK.pale;g.lineWidth=1.5;
      g.beginPath();g.moveTo(x,(a.cam+.5)*row);g.lineTo(x,(b.cam+.5)*row);g.stroke();g.globalAlpha=1;busy=true;
    }
    return busy;
  }

  const font=(px,weight)=>(weight||400)+' '+px+"px -apple-system,BlinkMacSystemFont,'PingFang SC','Noto Sans CJK SC',sans-serif";
  function write(g,text,x,y,{size=11,color=INK.muted,align='left',weight,max}={}) {
    g.font=font(size,weight);g.fillStyle=color;g.textAlign=align;g.textBaseline='middle';
    if(max)while(text.length>4&&g.measureText(text).width>max)text=text.slice(0,-2)+'…';
    g.fillText(text,x,y);
  }
  function half(g,wave,x,w,mid,tall,up) {
    const step=w/wave.length;
    for(let i=0;i<wave.length;i++){const v=Math.max(1,wave[i]*tall);g.fillRect(x+i*step,up?mid-1-v:mid+1,Math.max(1,step-1),v);}
  }
  function drawScope(now) {
    const {g,w,h}=fit(scope);if(!w)return false;
    const mid=Math.round(h/2),tall=h/2-28;
    g.fillStyle=INK.line;g.globalAlpha=.55;
    for(let i=1;i<12;i++)g.fillRect(Math.round(i*w/12),0,1,i%3?5:9);
    g.globalAlpha=1;if(mode!=='clocks')g.fillRect(0,mid,w,1);
    if(mode==='read'&&tape.length) {
      // The sound being read runs past the playhead, newest at the right.
      const step=3,age=(now-tape.stamp)/480;
      g.fillStyle=INK.playhead;
      const all=tape.flat(),visible=Math.ceil(w/step)+2;
      const end=w+(still()?0:96*step*Math.max(0,1-age));
      for(let k=0;k<Math.min(all.length,visible+60);k++) {
        const x=end-(k+1)*step;if(x>w||x<-step)continue;
        const v=Math.max(1,all[all.length-1-k]*tall);
        g.globalAlpha=x>w/2?1:.35+.65*x/(w/2);g.fillRect(x,mid-v,2,v*2);
      }
      g.globalAlpha=1;
      write(g,'正在听',12,14);write(g,reading,w-12,14,{align:'right',color:INK.text,max:w*.6});
      return !still()&&age<1;
    }
    if(mode==='clocks'&&shifts) {
      const t=still()?1:ease((now-shifts.at)/1300),row=(h-30)/shifts.rows.length;
      const far=Math.max(1,...shifts.rows.map(r=>Math.abs(r.s)));
      write(g,'各机位的时钟差（估算）',12,14);
      const centre=w*.5;g.fillStyle=INK.playhead;g.fillRect(centre,26,2,h-30);
      shifts.rows.forEach((r,i)=>{
        const y=28+(i+.5)*row,x=centre+(1-t)*r.s/far*w*.26,wide=w*.11,high=Math.max(4,Math.min(14,row-5));
        g.fillStyle=t>=1?INK.blue:INK.line;g.fillRect(x-wide,y-high/2,wide*2,high);
        write(g,r.name,12,y,{color:INK.text,max:w*.2});
        write(g,Math.abs(r.s)<.05?'基准':(r.s>0?'快 ':'慢 ')+Math.abs(r.s).toFixed(1)+' 秒',w-12,y,{align:'right'});
      });
      return t<1;
    }
    if(!show||now-show.at>(mode==='import'?2600:1150)) {
      const next=locks.shift()||((mode==='import'||mode==='lock')&&reel.length?reel[(reel.turn=(reel.turn||0)+1)%reel.length]:null);
      if(next)show={...next,at:now};
    }
    if(show) {
      const t=still()?1:ease((now-show.at)/420),locked=t>=1;
      // Drawn to scale (six seconds across), with a minimum so the move is visible.
      const real=show.moved/6*w,off=(Math.sign(real)||1)*Math.max(26,Math.min(w*.3,Math.abs(real)))*(1-t);
      const glow=locked&&!still()?Math.max(0,1-(now-show.at-420)/500):0;
      if(glow){g.globalAlpha=glow*.35;g.fillStyle=INK.blue;g.fillRect(0,mid-tall,w,tall*2);g.globalAlpha=1;}
      g.fillStyle=locked?INK.playhead:INK.muted;half(g,show.wa,0,w,mid,tall,true);
      g.fillStyle=locked?INK.pale:INK.muted;half(g,show.wb,off,w,mid,tall,false);
      const plate=(text,y)=>{g.font=font(12,600);const wide=Math.min(w-16,g.measureText(text).width+14);
        g.fillStyle=INK.panel;g.globalAlpha=.86;g.fillRect(8,y-10,wide,20);g.globalAlpha=1;
        write(g,text,15,y,{size:12,weight:600,color:INK.text,max:w-32});};
      plate(show.a,16);plate(show.b,h-16);
      if(locked){g.font=font(12,600);const text='对上了',wide=g.measureText(text).width+18;
        g.fillStyle=INK.blue;g.fillRect(w-wide-8,h-26,wide,20);write(g,text,w-8-wide/2,h-16,{size:12,weight:600,color:INK.text,align:'center'});}
      return !still()||Boolean(locks.length)||mode==='import';
    }
    const sweep=still()?.5:(now/2600)%1;
    g.fillStyle=INK.playhead;g.fillRect(sweep*w,8,2,h-16);
    write(g,mode==='import'?(window.TimeSyncHost?.id==='app'?'正在导出':'正在放进 '+(window.TimeSyncHost?.name||'Premiere')):'正在准备',12,14);
    return !still();
  }
  function frame(now) {
    raf=0;
    let busy=false;
    if(map.offsetParent)busy=drawMap(now)||busy;
    if(scope.offsetParent)busy=drawScope(now)||busy;
    if(busy)wake();
  }

  function begin(plan) {
    final=false;mode='idle';locks=[];reel=[];show=null;shifts=null;tape=[];links=[];hover=-1;count={read:0,total:0,locked:0};
    lanes(plan.cameras);clips=plan.clips.map(c=>({...c,state:'wait'}));layout(false);publish();wake();
  }
  function feed(rows) {
    const now=performance.now();
    for(const r of rows) {
      if(r.e==='clips') {
        lanes(r.cameras);const ends=new Map();
        clips=r.clips.map(([cam,start,len,name,audio])=>{
          const at=start==null?(ends.get(cam)||0):start;ends.set(cam,Math.max(ends.get(cam)||0,at+len));
          return {cam,start:at,len,name,audio:Boolean(audio),state:'wait'};});
        count={read:0,total:clips.length,locked:0};mode='read';layout(false);
      } else if(r.e==='wave'&&clips[r.i]) {
        const c=clips[r.i];c.wave=digits(r.w);c.state='read';count.read++;reading=cameras[c.cam]+' · '+stem(c.name);
        if(!tape.stamp||now-tape.stamp>480){tape.push(c.wave);if(tape.length>5)tape.shift();tape.stamp=now;}
      } else if(r.e==='clocks'&&r.at.length===clips.length) {
        // How far each camera's clock was off, against the camera with most clips.
        const moved=cameras.map((name,cam)=>{const i=clips.findIndex((c,k)=>c.cam===cam&&r.at[k]!=null);
          return {name,s:i<0?null:clips[i].start-r.at[i],n:clips.filter(c=>c.cam===cam).length};}).filter(m=>m.s!=null);
        const base=moved.slice().sort((a,b)=>b.n-a.n)[0];
        shifts={at:now,rows:moved.map(m=>({name:m.name,s:m.s-base.s}))};
        const low=Math.min(...r.at.filter(t=>t!=null));
        clips.forEach((c,i)=>{if(r.at[i]!=null)c.start=r.at[i]-low;});
        mode='clocks';layout(true);
      } else if(r.e==='lock'&&clips[r.a]&&clips[r.b]) {
        const a=clips[r.a],b=clips[r.b];count.locked++;
        for(const c of [a,b]){if(c.state!=='aligned')c.flash=now;c.state='aligned';}
        links.push({a:r.a,b:r.b,at:now});if(links.length>24)links.shift();
        if(r.wa) {
          const pair={wa:relief(r.wa),wb:relief(r.wb),moved:r.moved,a:cameras[a.cam]+' · '+stem(a.name),b:cameras[b.cam]+' · '+stem(b.name)};
          locks.push(pair);if(locks.length>4)locks.shift();
          reel.push(pair);if(reel.length>60)reel.shift();
        }
        if(mode==='read'||mode==='idle'||mode==='clocks'&&now-shifts.at>1600)mode='lock';
      }
    }
    if(mode==='clocks'&&count.locked)setTimeout(()=>{if(mode==='clocks'){mode='lock';wake();}},Math.max(0,1700-(now-shifts.at)));
    publish();wake();
  }
  function finish(plan) {
    const seen=new Map(clips.filter(c=>c.wave).map(c=>[c.name,c.wave]));
    final=true;lanes(plan.cameras);clips=plan.clips.map(c=>({...c,wave:seen.get(c.name)}));links=[];layout(false);publish();wake();
  }
  function at(event) {
    if(!final)return -1;
    const box=map.getBoundingClientRect(),x=(event.clientX-box.left)/box.width,cam=Math.floor((event.clientY-box.top)/box.height*cameras.length);
    let best=-1,near=4/box.width;
    clips.forEach((c,i)=>{if(c.cam!==cam)return;const d=x<c.to[0]?c.to[0]-x:x>c.to[1]?x-c.to[1]:0;if(d<=near&&(best<0||d<near)){near=d;best=i;}});
    return best;
  }
  const said={aligned:'已对齐',review:'声音没把握，按时间放好',alone:'当时只有这个机位在录',different:'同时在拍，但声音不同（多半不在一处），已按时间放好'};
  map.addEventListener('mousemove',e=>{const i=at(e);if(i===hover)return;hover=i;map.style.cursor=i<0?'default':'pointer';
    tip.textContent=i<0?tip.dataset.rest||'':cameras[clips[i].cam]+' · '+clips[i].name+' · '+said[clips[i].state]+(onPick?'，点一下跳过去':'');wake();});
  map.addEventListener('mouseleave',()=>{hover=-1;tip.textContent=tip.dataset.rest||'';wake();});
  map.addEventListener('click',e=>{const i=at(e);if(i>=0&&onPick)onPick(clips[i]);});
  if(window.ResizeObserver){const watch=new ResizeObserver(wake);watch.observe(map);watch.observe(scope);}
  return {begin,feed,finish,wake,stats:()=>({...count,mode}),
    importing(){mode='import';show=null;wake();},
    done(pick){mode='done';onPick=pick;wake();},
    clear(){onPick=null;hover=-1;final=false;mode='idle';}};
}
window.TimeSyncStage={create,squeeze};
})();
