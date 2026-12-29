import {Capture} from "/capture.js";
import {monitor} from "/monitor.js";

const $=id=>document.getElementById(id);
let session=null, issue="", starting=false;
const error=text=>{$("error").hidden=!text;$("error").textContent=text;};

function packet(s,kind,time,data){
  if(s.ws.readyState!==WebSocket.OPEN||!s.ready)return;
  const buffer=new ArrayBuffer(9),view=new DataView(buffer);
  view.setUint8(0,kind);view.setFloat64(1,time,true);
  s.ws.send(new Blob([buffer,data]));
}

function settings(){
  const live=$("control").value==="live";
  $("targetRow").hidden=!live;
  $("modeNote").textContent=live ? issue||"NanoMage captures and controls the selected display directly on this Mac. Focus the target window when prompted. NanoMage can return to it for follow-ups. Press Escape to stop." :
    "Preview shows the proposed actions without sending input. You can share a window, tab or display.";
  $("connect").disabled=starting||!!(live&&(issue||!$("display").value));
  $("connect").textContent=starting?"Connecting…":live?"Start live control":"Share screen";
  $("voiceOptions").hidden=!$("voice").checked;
  $("voiceNote").textContent=$("activation").value==="push"?
    "No wake word needed. Hold the button while speaking and release to send one command under eight seconds.":
    "Start each command with “Computer”. Speech interrupts active tasks. Whisper runs locally.";
  for(const id of ["voice","control","display","activation","language","microphone"])$(id).disabled=starting;
}
async function microphones(){
  const select=$("microphone");
  try{
    const devices=await navigator.mediaDevices.enumerateDevices();
    const selected=select.value;
    const inputs=devices.filter(d=>d.kind==="audioinput"&&d.deviceId&&d.deviceId!=="default");
    select.replaceChildren(new Option("System default",""),...inputs.map((d,i)=>
      new Option(d.label||"Microphone "+(i+1),d.deviceId,false,d.deviceId===selected)));
  }catch{
    select.replaceChildren(new Option("System default",""));
  }
}
export function actionText(a){
  let label=a.op.replaceAll("_"," ");
  if(a.keys)label+=" · "+a.keys.join(" + ").toUpperCase();
  if(a.key)label+=" · "+a.key;
  if(a.text)label+=" · “"+a.text+"”";
  if(a.x!=null)label+=" · "+Math.round(a.x*100)+"%, "+Math.round(a.y*100)+"%";
  if(a.to_x!=null)label+=" → "+Math.round(a.to_x*100)+"%, "+Math.round(a.to_y*100)+"%";
  if(a.dy)label+=" · "+a.dy+" lines";
  return label[0].toUpperCase()+label.slice(1);
}
export function desktop({say,refresh,selectFast,workspace,getHistory,setHistory}){
  const show=async()=>{
    error("");
    $("setup").showModal();
    issue="Checking access…";
    settings();
    try{
      const info=await (await fetch("/targets")).json();
      issue=info.issue;
      $("display").replaceChildren(...info.displays.map(d=>new Option(
        d.name+" #"+d.id+" · "+d.bounds.slice(2).join(" × "),d.id,false,d.primary)));
    }catch{issue="Could not list displays. Check the local service.";}
    settings();
  };
  function done(s,reason){
    if(session!==s)return;
    session=null;starting=false;
    s.monitor?.close();
    s.ready=false;
    if(s.ws?.readyState===WebSocket.OPEN)s.ws.send(JSON.stringify({op:"stop"}));
    s.ws?.close();
    s.capture.close().catch(()=>{});
    if($("setup").open)$("setup").close();
    if(!workspace){
      $("agentBar").hidden=true;
      $("cancelGoal").hidden=true;
    }else workspace.closed(reason);
    $("control").value="preview";
    $("voice").checked=false;
    refresh();settings();
    if(reason)error(reason);
  }
  function onEvent(s,event){
    if(session!==s)return;
    if(!s.live && event.fps)s.capture.setFPS(event.fps);
    if(event.kind==="capture_rate")return;
    if(Array.isArray(event.history))setHistory(event.history);
    const m=s.monitor;
    const control=data=>{
      if(s.ready&&s.ws.readyState===WebSocket.OPEN)s.ws.send(JSON.stringify(data));
    };
    if(workspace && m && !["frame","clock","refresh","error"].includes(event.kind)){
      workspace.event(event);
      return;
    }
    if(m&&["wait","command","reply","cancelled"].includes(event.kind))m.retry(event);
    switch(event.kind){
    case "ready":
      s.config=event.config;
      s.ready=true;starting=false;selectFast();
      $("setup").close();
      s.monitor=(workspace?.mount||monitor)(s,{
        control,error,cancel:()=>control({op:"cancel"}),disconnect:()=>done(s),
        audio:(stamp,pcm)=>packet(s,2,stamp,pcm)
      });
      refresh();settings();
      if(s.live){
        s.monitor.frame();
        if(s.voice)s.capture.captureAudio(s.monitor.pcm).catch(e=>done(s,e.message));
      }else{
        s.capture.start({
          ready:()=>s.ws.bufferedAmount<512*1024,
          frame:(stamp,blob,canvas)=>{packet(s,1,stamp,blob);s.monitor.frame(canvas);},
          pcm:s.monitor.pcm
        }).catch(e=>done(s,e.message));
      }
      break;
    case "frame":
      if(s.live)m.frame(event.jpeg);
      break;
    case "clock":
      if(s.live)break;
      s.clockId=event.id;
      control({op:"clock",id:event.id,stamp:s.capture.elapsed()});
      break;
    case "refresh":
      if(s.live||event.id!==s.clockId)break;
      if(s.refreshId!==event.id){
        s.refreshId=event.id;
        m.log("Waiting for fresh frames. Requesting a new screen sample.");
      }
      s.capture.requestFrame().catch(e=>done(s,e.message));
      break;
    case "retry_unavailable":
      m.speech("");m.log(event.text);
      say(event.request,"user");say(event.text,"agent");
      if(!event.active||event.waiting)m.phase(event.waiting?"Waiting for your reply":"Ready",event.waiting);
      break;
    case "command":{
      error("");
      m.plan();
      m.resetHold();
      const voice=event.source==="voice";
      if(voice)m.speech("Accepted · "+event.text);
      m.log((voice?"Voice":"Typed")+" · "+event.text);
      say(event.text,"user");
      m.phase("Reading screen");break;
    }
    case "phase":
      if(event.replan)m.plan();
      m.phase(event.text);m.log(event.text);break;
    case "proposal":{
      const step="Step "+event.step+" · "+actionText(event.action);
      const next=(event.upcoming||[]).map((a,i)=>
        (s.live?"Queued":"Planned")+" "+(event.step+i+1)+" · "+actionText(a));
      say(s.live?step:[step,...next].join("\n"),"operation");
      if(s.live)m.plan(next);
      m.phase(s.live?"Checking target":"Checking preview");m.log(step);break;
    }
    case "receipt":{
      const result=event.status[0].toUpperCase()+event.status.slice(1)+(event.reason?" · "+event.reason.replaceAll("_"," "):"");
      say(result,"receipt");m.log(result);break;
    }
    case "check":{
      if(event.status!=="pending"&&event.status!=="uncertain")m.plan();
      const label={keep:"Plan confirmed",replace:"Plan revised",limit:"Action limit reached"}[event.update]||event.status;
      const result=label+" · "+event.text;
      say(result,"receipt");m.log(result);break;
    }
    case "wait":
      m.plan();
      m.phase("Waiting for your reply");m.log(event.text);say(event.text,"agent");break;
    case "hearing":
      if(event.interrupted)m.plan();
      if(event.interrupted)m.log("Speech interrupted the previous command.");
      m.phase(event.stage==="transcribing"?"Transcribing":event.stage==="recording"?"Recording":"Listening");
      m.speech(event.text);
      if(event.stage)m.log(event.text);
      break;
    case "heard":
      m.resetHold();
      m.phase(event.waiting?"Waiting for your reply":"Ready",event.waiting);
      m.speech((event.transcript?"Heard “"+event.transcript+"” · ":"")+event.text);
      m.log("Ignored · "+event.text);
      break;
    case "continuous":
      m.phase("Waiting for quiet",event.waiting);
      m.speech(event.text);m.log(event.text);break;
    case "quiet":
      m.phase(event.waiting?"Waiting for your reply":"Ready",event.waiting);
      m.speech(event.text);m.log(event.text);break;
    case "skipped":m.log(event.text);break;
    case "cancelled":
      m.plan();
      if(s.voice)m.speech(s.push?"Hold to talk and release to send.":"Say “Computer” followed by your command.");
      m.resetHold();m.phase("Ready",false);m.log(event.text);say(event.text,"agent");break;
    case "reply":
      m.plan();
      m.resetHold();m.phase("Ready",false);m.log(event.text);say(event.text,"agent");break;
    case "error":done(s,event.text);break;
    }
  }
  $("connect").onclick=async()=>{
    if(session||starting)return;
    const s=session={live:$("control").value==="live",voice:$("voice").checked,
      push:$("voice").checked&&$("activation").value==="push",
      language:$("language").value, screen:Number($("display").value)};
    s.capture=new Capture(e=>done(s,e instanceof Error?e.message:s.live?"Microphone disconnected.":"Screen sharing ended."));
    starting=true;settings();
    try{
      const options={mode:s.live?"live":"preview",mic:s.voice,
        voice:s.push?"push":"wake",language:s.language};
      if(workspace)options.workspace=true;
      if(s.live){
        options.screen=s.screen;
        if(s.voice)await s.capture.openMicrophone($("microphone").value);
      }else{
        await s.capture.open(s.voice,$("microphone").value);
        const t=s.capture.track.getSettings();
        options.size=[t.width,t.height];
      }
      if(session!==s){s.capture.release();return;}
      const ws=s.ws=new WebSocket("ws://"+location.host+"/agent");
      ws.onopen=()=>ws.send(JSON.stringify({...options,history:getHistory()}));
      ws.onmessage=e=>onEvent(s,JSON.parse(e.data));
      ws.onclose=()=>done(s,"Agent disconnected. Reconnect to continue.");
    }catch(e){done(s,e.message);}
  };
  $("control").onchange=settings;
  $("voice").onchange=()=>{settings();if($("voice").checked)microphones();};
  $("activation").onchange=settings;
  $("setup").onclose=()=>{if(session&&!session.ready)done(session);};
  if(!workspace)$("agent").onclick=()=>session?done(session):show();
  window.addEventListener("pagehide",()=>{if(session)done(session);});
  if(!workspace)window.addEventListener("keydown",e=>{if(e.key==="Escape"&&session)done(session);});
  return {
    setup:show,
    connected:()=>!!session?.ready,
    disconnect:()=>{if(session)done(session);},
    send:text=>{session.monitor.resetHold();session.ws.send(JSON.stringify({op:"command",text}));},
  };
}
