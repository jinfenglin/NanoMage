"use strict";
const el = id => document.getElementById(id);
const {events, name:filename, origin, duration, rate} = JSON.parse(el("index").textContent);
const group = e => ["video","audio"].includes(e.kind) ? e.kind : "other";
const clamp = (n,lo,hi) => Math.max(lo,Math.min(n,hi));
const pad = n => String(n).padStart(2,"0");
const format = (us,precise=true) => {
  const ms=Math.floor(us/1000);
  return pad(Math.floor(ms/60000))+":"+pad(Math.floor(ms/1000)%60)+
    (precise ? "."+String(ms%1000).padStart(3,"0") : "");
};
const pretty = n => n.toLocaleString("en-US");
const tab = {video:"Video", audio:"Audio", other:"Activity"};
const colors = {video:"#ae9afb",audio:"#64e2cb",other:"#f9bc71"};
events.forEach(e=>e.t=e.source-origin);
const tracks = Object.keys(tab).map(key=>({key,items:events.filter(e=>group(e)===key)}))
  .filter(track=>track.items.length);
const frames = events.filter(e=>e.kind==="video");
const samples = el("pcm").textContent;
const audio = samples ? new AudioBuffer({numberOfChannels:1, length:Math.floor(samples.replace(/=+$/,"").length*3/8), sampleRate:rate}) : null;
const levels = [];
if (audio) {
  const encoded=atob(samples), values=audio.getChannelData(0);
  for(let i=0;i<values.length;i++){
    const sample=encoded.charCodeAt(i*2) | encoded.charCodeAt(i*2+1)<<8;
    values[i]=(sample>=32768 ? sample-65536 : sample)/32768;
    const block=Math.floor(i/80);
    levels[block]=Math.max(levels[block]||0, Math.abs(values[i]));
  }
}
el("name").textContent=filename;
document.title=filename+" · NanoMage";
const first=frames[0]?.meta;
el("spec").textContent=[
  first && first.width+" × "+first.height+" capture",
  audio && rate/1000+" kHz mono", pretty(events.length)+" events"
].filter(Boolean).join("   ·   ");
el("placeholder").textContent=frames.length ? "Loading frame…" : audio ? "Audio recording" : "Activity log";
el("seek").max=duration;
el("length").textContent=" / "+format(duration);
el("sound").disabled=!audio;
for(const {key,items} of tracks) {
  const label=document.createElement("div");
  const kind=document.createElement("span");
  kind.className="kind "+key;
  kind.textContent=tab[key];
  const count=document.createElement("small");
  count.textContent=pretty(items.length)+" events";
  label.append(kind,count);
  el("labels").append(label);
  el("filter").add(new Option(tab[key],key));
}

// All playhead positions and event comparisons use integer microseconds.
function preceding(list,time) {
  let low=0, high=list.length;
  while(low<high) {
    const mid=(low+high)>>>1;
    if(list[mid].t<=time) low=mid+1;
    else high=mid;
  }
  return low-1;
}

let filtered=events, selected=null, currentFrame=-1, rowStart=-1;
const list=el("list"), rows=el("rows"), rowHeight=34;
function drawRows(force=false) {
  const start=Math.max(0,Math.floor(list.scrollTop/rowHeight)-4);
  if(!force && start===rowStart) return;
  rowStart=start;
  const end=Math.min(filtered.length,start+Math.ceil(list.clientHeight/rowHeight)+9);
  rows.replaceChildren();
  for(let i=start;i<end;i++){
    const event=filtered[i];
    const row=document.createElement("button");
    row.className="row";
    row.style.top=(i*rowHeight)+"px";
    row.dataset.seq=event.seq;
    row.setAttribute("aria-current",String(event===selected));
    for(const value of ["#"+event.seq,event.kind,format(event.t)]) {
      const cell=document.createElement("span");
      cell.textContent=value;
      row.append(cell);
    }
    row.children[1].className="kind "+group(event);
    row.onclick=()=>seek(event.t,event);
    rows.append(row);
  }
}
list.addEventListener("scroll",()=>drawRows());
function selectEvent(event,follow=true) {
  if(!event || selected===event) return;
  selected=event;
  const idx=preceding(filtered,event.t);
  const pos=(filtered[idx]===event ? idx : filtered.indexOf(event))*rowHeight;
  if(follow && (pos<list.scrollTop || pos+rowHeight>list.scrollTop+list.clientHeight)){
    list.scrollTop=Math.max(0,pos-list.clientHeight/2);
    drawRows();
  }
  for(const row of rows.children) row.setAttribute("aria-current",String(+row.dataset.seq===event.seq));
  el("selected").textContent="Event #"+event.seq+" · "+event.kind;
  el("source").textContent=format(event.source);
  el("ready").textContent=format(event.ready);
  el("delay").textContent=((event.ready-event.source)/1000).toFixed(1)+" ms";
  const m=event.meta;
  const text=event.kind==="audio" ? m.samples+" samples · "+m.rate/1000+" kHz · "+m.source :
    event.kind==="video" ? m.width+" × "+m.height+" · "+m.source+(m.window_id ? " "+m.window_id : "") :
    m.text || JSON.stringify(m);
  el("meta").textContent=text;
  el("meta").title=text;
  if(!frames.length && !audio)el("placeholder").textContent=text;
}
function filter() {
  const key=el("filter").value;
  filtered=key ? events.filter(e=>group(e)===key) : events;
  rows.style.height=(filtered.length*rowHeight)+"px";
  el("count").textContent=pretty(filtered.length);
  selected=null;
  list.scrollTop=0;
  drawRows(true);
  selectEvent(filtered[Math.max(0,preceding(filtered,position))]);
}

// The same clock drives audio, video and event highlighting. Seeking discards the
// previous audio source, so no scheduled sound can leak across a seek or pause.
let context=null, gain=null, node=null, playing=false, muted=false;
let position=0, anchor=0, since=0, speed=1, animation=0;
function clock(){ return context ? context.currentTime : performance.now()/1000; }
function stopSource(){
  cancelAnimationFrame(animation);
  if(node){node.stop();node.disconnect();node=null;}
}
function startSource(){
  stopSource();
  anchor=position;
  since=clock();
  if(audio && position<1e6*audio.duration){
    node=context.createBufferSource();
    node.buffer=audio;
    node.playbackRate.value=speed;
    node.connect(gain);
    node.start(since,position/1e6);
  }
  animation=requestAnimationFrame(advance);
}
function advance(){
  if(!playing) return;
  position=clamp(Math.round(anchor+(clock()-since)*speed*1e6),0,duration);
  paint();
  if(position===duration) pause();
  else animation=requestAnimationFrame(advance);
}
function pause(){
  playing=false;
  stopSource();
  el("playIcon").setAttribute("d","M6 3 21 12 6 21z");
  el("play").setAttribute("aria-label","Play");
}
async function toggle(){
  if(playing){pause();return;}
  if(audio && !context){
    context=new AudioContext();
    gain=context.createGain();
    gain.gain.value=muted ? 0 : 1;
    gain.connect(context.destination);
  }
  if(context) await context.resume();
  if(position>=duration) position=0;
  playing=true;
  el("play").setAttribute("aria-label","Pause");
  el("playIcon").setAttribute("d","M6 4h4v16H6zM14 4h4v16h-4z");
  startSource();
}
function seek(time,event=null){
  pause();
  position=clamp(Math.round(time),0,duration);
  paint(event);
}
function step(delta){
  const at=preceding(frames,position);
  const i=delta>0 ? at+1 : (at>=0 && frames[at].t<position ? at : at-1);
  const frame=frames[i];
  if(frame) seek(frame.t);
}
function paint(event=null){
  const at=preceding(frames,position);
  const idx=at<0 && frames[0]?.t<20000 ? 0 : at;
  if(idx!==currentFrame) {
    currentFrame=idx;
    el("image").hidden=idx<0;
    el("placeholder").hidden=idx>=0;
    if(idx>=0) el("image").src="data:image/jpeg;base64,"+el("f"+frames[idx].seq).textContent;
    el("frameNumber").textContent=frames.length ? "Frame "+(idx+1)+" / "+frames.length : "";
  }
  if(idx<0 && frames.length) el("placeholder").textContent="Waiting for first frame";
  el("prev").disabled=!frames.length || position<=frames[0].t;
  el("next").disabled=!frames.length || at>=frames.length-1;
  el("now").textContent=format(position);
  el("seek").value=position;
  selectEvent(event || filtered[Math.max(0,preceding(filtered,position))],!event);
  drawTimeline();
}

// Paint static tracks once per viewport. Animate only the playhead.
const plot=el("plot"), backdrop=document.createElement("canvas");
let zoom=1, left=0, dirty=true, dragging=false;
const height=24+48*tracks.length;
plot.style.height=height+"px";
function drawTimeline(){
  const width=plot.clientWidth;
  if(!width) return;
  const dpr=devicePixelRatio || 1;
  const span=duration/zoom;
  if(!dragging && (position<left || position>left+span)){
    left=clamp(position-span/3,0,duration-span);
    dirty=true;
  }
  const x=t=>(t-left)/span*width;
  if(dirty) {
    plot.width=backdrop.width=Math.round(width*dpr);
    plot.height=backdrop.height=Math.round(height*dpr);
    const ctx=backdrop.getContext("2d");
    ctx.scale(dpr,dpr);
    ctx.font="11px monospace";
    const n=Math.max(2,Math.floor(width/110));
    for(let i=0;i<=n;i++){
      const p=width*i/n;
      ctx.textAlign=i===n ? "right" : i===0 ? "left" : "center";
      ctx.fillStyle="#a0a8b8";
      ctx.fillText(format(left+span*i/n, span<10000000),p,14);
      ctx.fillStyle="#363a43";
      ctx.fillRect(p,20,1,height);
    }
    tracks.forEach(({key,items},i)=>{
      const y=24+48*i;
      ctx.fillStyle=colors[key]+"10";
      ctx.fillRect(0,y+3,width,42);
      ctx.fillStyle=colors[key];
      if(key==="audio"){
        const first=Math.floor(left/5000), last=Math.min(levels.length,Math.ceil((left+span)/5000));
        for(let j=first;j<last;j++){
          const h=Math.min(19,Math.max(0.6,Math.sqrt(levels[j])*58));
          ctx.fillRect(x(j*5000),y+24-h,Math.max(1,width/span*5000),2*h);
        }
      }
      ctx.fillStyle=colors[key]+(key==="audio"?"50":"bb");
      for(let j=Math.max(0,preceding(items,left));j<items.length && items[j].t<=left+span;j++){
        ctx.fillRect(x(items[j].t),y+9,key==="audio"?1:2,30);
      }
    });
    dirty=false;
  }
  const ctx=plot.getContext("2d");
  ctx.drawImage(backdrop,0,0);
  ctx.fillStyle="#ff856f";
  const p=clamp(x(position),0,width)*dpr;
  ctx.fillRect(p,20*dpr,2*dpr,height*dpr);
  ctx.beginPath();
  ctx.arc(p,22*dpr,4*dpr,0,2*Math.PI);
  ctx.fill();
}
function changeZoom(factor) {
  zoom=clamp(zoom*factor,1,32);
  left=clamp(position-duration/zoom/2,0,duration-duration/zoom);
  el("zoom").textContent=zoom+"×";
  el("out").disabled=zoom===1;
  el("in").disabled=zoom===32;
  dirty=true;
  drawTimeline();
}
function scrub(e, snap=false){
  const rect=plot.getBoundingClientRect();
  const time=left+(e.clientX-rect.left)/rect.width*duration/zoom;
  const track=tracks[Math.floor((e.clientY-rect.top-24)/48)];
  if(snap && track){
    const i=preceding(track.items,time);
    const nearest=[track.items[i],track.items[i+1]].filter(Boolean)
      .sort((a,b)=>Math.abs(a.t-time)-Math.abs(b.t-time))[0];
    if(Math.abs(time-nearest.t)*rect.width*zoom/duration<7) {
      if(el("filter").value && el("filter").value!==track.key){el("filter").value="";filter();}
      seek(nearest.t,nearest);
      selectEvent(nearest);
      list.scrollTop=Math.max(0,filtered.indexOf(nearest)*rowHeight-list.clientHeight/2);
      return;
    }
  }
  seek(time);
}
plot.onpointerdown=e=>{dragging=true;plot.setPointerCapture(e.pointerId);scrub(e,true);};
plot.onpointermove=e=>{if(dragging)scrub(e);};
plot.onlostpointercapture=()=>{dragging=false;drawTimeline();};
el("out").onclick=()=>changeZoom(.5);
el("in").onclick=()=>changeZoom(2);
el("play").onclick=el("screen").onclick=toggle;
el("next").onclick=()=>step(1);
el("prev").onclick=()=>step(-1);
el("seek").oninput=e=>seek(+e.target.value);
el("filter").onchange=filter;
el("speed").onchange=e=>{speed=+e.target.value;if(playing)startSource();};
el("sound").onclick=()=>{
  muted=!muted;
  if(gain)gain.gain.value=muted ? 0 : 1;
  el("sound").setAttribute("aria-label",muted ? "Unmute" : "Mute");
  el("waves").setAttribute("d",muted ? "M16 9l6 6m-6 0 6-6" : "M16 8q4 4 0 8m3-11q7 7 0 14");
};
el("expand").onclick=()=>document.fullscreenElement ? document.exitFullscreen() : el("player").requestFullscreen();
if(!document.fullscreenEnabled)el("expand").style.display="none";
document.onkeydown=e=>{
  if(e.target.tagName==="SELECT" || e.altKey || e.ctrlKey || e.metaKey)return;
  if(e.code==="Space")toggle();
  else if(e.key==="ArrowLeft")step(-1);
  else if(e.key==="ArrowRight")step(1);
  else if(e.key.toLowerCase()==="m")el("sound").click();
  else return;
  e.preventDefault();
};
window.addEventListener("unhandledrejection",e=>{el("error").textContent=e.reason.message;});
new ResizeObserver(()=>{dirty=true;drawTimeline();drawRows(true);}).observe(el("timeline"));
filter();
changeZoom(1);
paint();
