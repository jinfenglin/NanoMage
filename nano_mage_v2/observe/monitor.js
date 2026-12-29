import {Capture} from "/capture.js";
const $=id=>document.getElementById(id);
const list=$("events"), preview=$("preview"), button=$("toggle"), mic=$("micOn");
const meter=$("levels").getContext("2d");
const levels=Array(50).fill(0);
const sampleRate=16000;
let session=null, events=[], filter="all", audioURL=null;

function clock(seconds, precise=false){
  const pad=x=>String(Math.floor(x)).padStart(2,"0");
  return pad(seconds/60)+":"+pad(seconds%60)+(precise?"."+Math.floor(10*seconds%10):"");
}
function message(text){
  $("warning").textContent=text;
  $("warning").hidden=!text;
}
function phase(label,live=false,busy=false){
  document.body.classList.toggle("live",live);
  $("state").textContent=label;
  button.disabled=busy;
  button.querySelector("use").setAttribute("href",live?"#stop":"#play");
  button.querySelector("span").textContent=live?"Stop capture":busy?label:"Start capture";
  mic.disabled=busy||live;
  render();
}
function level(pcm){
  let sum=0;
  if(pcm)for(const value of pcm)sum+=(value/32768)**2;
  levels.shift();
  levels.push(pcm?Math.min(1,Math.sqrt(sum/pcm.length)*7):0);
  meter.clearRect(0,0,570,88);
  levels.forEach((value,i)=>{
    const height=6+Math.round(value*79);
    meter.fillStyle=value>.025?"#199d87":"#ccd4e6";
    meter.beginPath();
    meter.roundRect(i*11.4,44-height/2,6,height,3);
    meter.fill();
  });
}
function render(){
  const follow=list.scrollHeight-list.scrollTop-list.clientHeight<72;
  const shown=events.filter(e=>filter==="all"||e.kind===filter);
  $("total").textContent=events.length;
  $("export").disabled=!events.some(e=>!e.partial);
  $("empty").hidden=!!shown.length;
  list.hidden=!shown.length;
  const live=!!session;
  $("emptyTitle").textContent=live?"Listening for activity":events.length?"No matching events":"Ready to capture";
  $("emptyText").textContent=live?"Switch to your shared window and work normally. New events appear as they’re processed.":
    events.length?"Choose another filter to see this capture.":"Start capture, then switch to the app you want to describe. Speak as you work.";
  const rows=shown.map(e=>{
    const li=document.createElement("li");
    li.className=e.kind+(e.partial?" partial":"");
    const cells={time:clock(e.start,true),strong:e.kind==="screen"?"Screen":"Voice",
      span:e.partial?"Transcribing…":e.kind==="voice"?"Whisper":"Mage-VL · "+e.latency.toFixed(1)+" s",
      p:e.text};
    for(const [tag,text] of Object.entries(cells)){
      const seek=tag==="time"&&audioURL;
      const el=document.createElement(seek?"button":tag);
      if(seek){
        el.className="seek";
        el.title="Play audio from "+text;
        el.onclick=()=>{
          $("audio").currentTime=e.start;
          $("audio").play().catch(()=>message("Use the audio player to start playback."));
        };
      }
      el.textContent=text;
      li.append(el);
    }
    return li;
  });
  list.replaceChildren(...rows);
  if(follow)list.scrollTop=list.scrollHeight;
}
function addEvent(e){
  if(e.kind==="voice")events=events.filter(old=>old.kind!=="voice"||old.start!==e.start);
  if(e.text)events.push(e);
  events.sort((a,b)=>a.start-b.start);
  render();
}
for(const tab of document.querySelectorAll(".tabs button"))tab.onclick=()=>{
  filter=tab.dataset.channel;
  for(const other of document.querySelectorAll(".tabs button"))other.setAttribute("aria-pressed",String(other===tab));
  render();
};

$("export").onclick=()=>{
  const lines=events.filter(e=>!e.partial).map(e=>"["+clock(e.start,true)+" – "+clock(e.end,true)+"] "+(e.kind==="voice"?"Voice":"Screen")+" · "+e.text);
  const link=document.createElement("a");
  link.download="nanomage-timeline.txt";
  link.href=URL.createObjectURL(new Blob([lines.join("\n")+"\n"],{type:"text/plain;charset=utf-8"}));
  link.click();
  setTimeout(()=>URL.revokeObjectURL(link.href),2000);
};
function wav(s){
  const header=new ArrayBuffer(44), view=new DataView(header);
  const field=(offset,text)=>new Uint8Array(header,offset,text.length).set(new TextEncoder().encode(text));
  field(0,"RIFF");view.setUint32(4,36+s.bytes,true);field(8,"WAVEfmt ");
  view.setUint32(16,16,true);view.setUint16(20,1,true);view.setUint16(22,1,true);
  view.setUint32(24,sampleRate,true);view.setUint32(28,sampleRate*2,true);
  view.setUint16(32,2,true);view.setUint16(34,16,true);field(36,"data");view.setUint32(40,s.bytes,true);
  return new Blob([header,...s.audio],{type:"audio/wav"});
}
function packet(s,kind,stamp,payload){
  if(s.socket?.readyState!==WebSocket.OPEN)return;
  const buf=new ArrayBuffer(9), view=new DataView(buf);
  view.setUint8(0,kind);view.setFloat64(1,stamp,true);
  s.socket.send(new Blob([buf,payload]));
}
function reset(){
  events=[];
  document.querySelector('[data-channel="all"]').click();
  if(audioURL)URL.revokeObjectURL(audioURL);
  audioURL=null;
  $("recording").hidden=true;
  $("audio").pause();$("audio").removeAttribute("src");
  $("downloadVoice").removeAttribute("href");
  $("timer").textContent="00:00";$("videoRate").textContent="0 frames";$("audioTime").textContent="0.0 s audio";
}
async function stop(s){
  if(s!==session||s.ending)return;
  s.ending=true;
  phase("Finishing",false,true);
  clearInterval(s.timer);
  await s.capture.close();
  s.sealed=true;
  if(s.bytes){
    audioURL=URL.createObjectURL(wav(s));
    $("audio").src=audioURL;
    $("downloadVoice").href=audioURL;
    $("recording").hidden=false;
    s.audio=[];
  }
  if(s.socket?.readyState===WebSocket.OPEN&&s.started){
    s.socket.send("stop");
    s.timeout=setTimeout(()=>{if(s===session){message("Analysis timed out. Completed entries and audio are available.");s.socket.close();finish(s);}},130000);
  }else{
    s.socket?.close();
    finish(s);
  }
}
function finish(s){
  if(s!==session)return;
  clearTimeout(s.timeout);
  session=null;
  preview.width=1;preview.hidden=true;$("illustration").hidden=false;
  $("screenInfo").textContent="Choose a screen, window or tab when you start.";
  levels.fill(0);level();
  mic.onchange();
  if(audioURL)$("micInfo").textContent="Select a timeline timestamp to replay the audio from there.";
  phase(s.started?"Stopped":"Ready");
}
function connect(s){
  return new Promise((resolve,reject)=>{
    const ws=s.socket=new WebSocket("ws://"+location.host+"/live?mic="+Boolean(s.capture.mic));
    ws.onmessage=({data})=>{
      if(s!==session)return;
      const event=JSON.parse(data);
      if(event.kind==="ready")resolve();
      else if(event.kind==="capture_rate")s.capture.setFPS(event.fps);
      else if(event.kind==="warning")message(event.text);
      else if(event.kind==="error"){message(event.text);reject(new Error(event.text));if(s.started)stop(s);}
      else if(event.kind==="done"){s.done=true;finish(s);}
      else addEvent(event);
    };
    ws.onclose=()=>{
      if(s!==session||s.done)return;
      if(!s.started){reject(new Error("Could not connect to the local monitor."));return;}
      message("Connection closed before analysis finished. Your audio is still available in this tab.");
      if(s.sealed)finish(s);else stop(s);
    };
  });
}
async function start(){
  message("");
  if(!navigator.mediaDevices?.getDisplayMedia){message("Open this page in a desktop browser that supports screen sharing, such as Chrome.");return;}
  const s=session={frames:0,bytes:0,audio:[]};
  phase("Preparing",false,true);
  s.capture=new Capture(error=>{
    if(error instanceof Error)message(error.message);
    stop(s);
  });
  try{
    await s.capture.open(mic.checked);
    if(s.ending)return;
    await connect(s);
    if(s.ending)return;
    reset();
    s.started=true;
    const surface=s.capture.track.getSettings().displaySurface;
    $("screenInfo").textContent=({monitor:"Display",window:"Window",browser:"Browser tab"}[surface]||"Screen")+" shared · adaptive FPS";
    $("micInfo").textContent=mic.checked?"Recording · 16 kHz mono · Whisper":"Microphone off";
    phase("Live",true);
    s.timer=setInterval(()=>{$("timer").textContent=clock(s.capture.elapsed());},250);
    await s.capture.start({
      ready:()=>s.socket.bufferedAmount<512*1024,
      frame:(stamp,blob,canvas)=>{
        packet(s,1,stamp,blob);
        preview.width=canvas.width;preview.height=canvas.height;
        preview.getContext("2d").drawImage(canvas,0,0);
        preview.hidden=false;$("illustration").hidden=true;
        $("videoRate").textContent=(++s.frames)+" frames · target "+s.capture.fps+" fps";
      },
      pcm:(stamp,pcm)=>{
        if(s!==session)return;
        // Insert silence for startup and source gaps so WAV time matches screen time.
        const gap=Math.round(stamp*sampleRate)-s.bytes/2;
        if(gap>0){s.audio.push(new Int16Array(gap));s.bytes+=gap*2;}
        s.audio.push(pcm.buffer);s.bytes+=pcm.byteLength;
        packet(s,2,stamp,pcm);
        level(pcm);
        $("audioTime").textContent=(s.bytes/(sampleRate*2)).toFixed(1)+" s audio";
      }
    });
  }catch(error){
    if(s.ending)return;
    const source=s.capture.source;
    const advice=source==="microphone"?" Allow microphone access or switch it off for screen-only capture.":
      source==="screen"?" Choose a display, window or tab and allow screen recording for your browser.":"";
    message("Could not start "+source+". "+error.message+advice);
    await stop(s);
  }
}
mic.onchange=()=>{$("micInfo").textContent=mic.checked?"Record your voice and transcribe it locally with Whisper.":"Screen descriptions only. Voice recording is off.";};
button.onclick=()=>{if(session)stop(session);else start();};
window.addEventListener("pagehide",()=>{
  if(session){session.ending=true;clearInterval(session.timer);session.capture.release();session.capture.context?.close();session.socket?.close();}
});
level();
