import {desktop,actionText} from "/agent.js";
import {voiceControls} from "/voice.js";
import {icon,paint} from "./icons.js";
import {Task,button,duration,escapeText,renderTask} from "./task.js";
import {conversation} from "./conversation.js";
import {compact} from "./compact.js";
import {configuration} from "./settings.js";

const $=id=>document.getElementById(id);
const now=()=>performance.now()/1000;
paint(document);
const preferences=configuration();

let session=null,task=new Task(),ended="",historyOpen=false,filter="All",hidden=false;
let frameCount=0,lastFrame=0,samples=[],speechText="",heard="",hearing=false;
let inputPending=false,activity=[],questionRow=null,modelState="Checking";
const small=compact(act,report);
const chat=conversation(send,small.syncChat);
const agent=desktop({selectFast(){},refresh(){},workspace:{mount,event,closed},
  getHistory:chat.getHistory,setHistory:chat.setHistory});

async function checkModel(){
  try{
    const response=await fetch("/desktop/status",{cache:"no-store"});
    const info=await response.json();
    modelState=info.ready?"Ready":"Starts on demand";
  }catch{modelState="Status unavailable";}
  const badge=document.querySelector(".model");
  badge.title="Mage-VL · "+modelState;
  badge.classList.toggle("offline",modelState!=="Ready");
}

function report(reason){
  $("error").hidden=!reason;
  $("error").textContent=reason;
}
function log(kind,text){
  const time=new Date().toLocaleTimeString([],{hour12:false});
  activity.unshift([time,kind,text]);
  activity.length=Math.min(activity.length,200);
  if(historyOpen)showEvents();
}
function showEvents(){
  $("filters").innerHTML=["All","Typed","Voice","Agent","Action","Screen"].map(f=>
    '<button data-filter="'+f+'" aria-pressed="'+(filter===f)+'">'+f+'</button>').join("");
  const rows=activity.filter(r=>filter==="All"||r[1]===filter);
  $("events").innerHTML=rows.length?rows.map(row=>'<tr>'+row.map(s=>'<td>'+escapeText(s)+'</td>').join("")+'</tr>').join(""):
    '<tr><td colspan="3">No events in this category yet.</td></tr>';
}
function view(page,navigate=true){
  historyOpen=page==="history";
  $("work").hidden=page!=="home";
  $("activity").hidden=!historyOpen;
  $("settingsPage").hidden=page!=="preferences";
  for(const id of ["home","history","preferences"])$(id).setAttribute("aria-pressed",String(id===page));
  if(navigate){
    const url=page==="preferences"?"/desktop/settings":page==="history"?"/desktop#activity":"/desktop";
    if(location.pathname+location.hash!==url)window.history.pushState(null,"",url);
  }
  if(historyOpen)showEvents();
  else if(page==="preferences")preferences.open();
  else{fitImage();chat.resize();chat.latest();}
}
function route(){
  view(location.pathname==="/desktop/settings"?"preferences":location.hash==="#activity"?"history":"home",false);
}
function speech(text){
  speechText=text;
  $("speech").textContent=text;
  $("speech").hidden=!text;
  $("correct").hidden=!heard;
}
function each(id,fn){
  const main=$(id),other=small.doc()?.getElementById(id);
  if(main)fn(main);
  if(other)fn(other);
}
function updateSmall(){
  if(!session)return;
  small.update({
    target:(session.live?"Live · ":"Preview · ")+session.target,
    phase:hearing?"Listening to speech":task.heading,
    speech:session.muted?"Mic muted":speechText||(session.voice?(session.push?"":"Listening for “Computer”"):""),
    push:session.push,voice:session.voice,running:task.state==="running",
    paused:task.state==="paused",canStop:task.busy||hearing||inputPending
  });
}
function render(){
  renderTask(task,session,ended);
  $("app").classList.toggle("can-stop",task.busy);
  $("float").disabled=!session;
  $("disconnect").hidden=!session;
  $("historyStop").hidden=!session||(!task.busy&&!hearing&&!inputPending);
  $("settingsStop").hidden=$("historyStop").hidden;
  $("settingsSession").hidden=!session;
  $("displayName").textContent=session?.target||"Screen preview";
  $("mode").classList.toggle("inactive",!session?.live);
  $("mode").innerHTML='<b class="dot"></b>'+(session?.live?"Live control":session?"Preview":"Disconnected");
  $("voiceButton").hidden=!!session?.push;
  $("voiceButton").title=session?.voice?(session.muted?"Unmute microphone":"Mute microphone"):"Enable the microphone in session settings";
  $("voiceButton").setAttribute("aria-label",$("voiceButton").title);
  $("voiceButton").innerHTML=icon(session?.muted?"muted":"mic");
  $("talk").hidden=!session?.push;
  $("level").hidden=!session?.voice;
  $("micLabel").textContent=!session?.voice?"Mic off":session.muted?"Muted":session.push?"Hold to talk":"Listening for “Computer”";
  $("resumeMic").hidden=!session?.voice||session.capture.context.state==="running";
  $("hide").disabled=$("expand").disabled=!session;
  $("fresh").classList.toggle("off",!session);
  if(!session){
    $("veil").hidden=false;
    $("veil").innerHTML='<span class="screen-logo">'+icon("monitor")+icon("cursor")+'</span><h1>Connect your screen</h1><p>Preview actions or control a display on this Mac.</p>'+button("setup","Start session","play","primary");
  }
  $("pointer").hidden=true;
  const point=task.current?.action;
  if(session&&!hidden&&point?.x!=null&&point?.y!=null){
    $("pointer").style.left=(point.x*100)+"%";
    $("pointer").style.top=(point.y*100)+"%";
    $("pointer").hidden=false;
  }
  updateSmall();refreshTime();
}
function refreshTime(){
  $("timer").textContent=duration(task.seconds);
  const age=now()-lastFrame;
  const stalled=session&&age>4;
  const label=!session?"Screen off":!frameCount?"Waiting for video":stalled?"Stalled · "+Math.floor(age)+"s":"Updated "+age.toFixed(1)+"s ago";
  $("fresh").innerHTML=icon("pulse")+label;
  $("fresh").classList.toggle("weak",!!stalled);
  $("fresh").setAttribute("aria-label",label+" · Diagnostics");
  if(!session)return;
  session.voiceInput.update();
  $("voiceMode").title=$("micStatus").textContent;
  const trouble=session.voice&&!session.muted&&!$("micStatus").textContent.startsWith("Mic on");
  $("micStatus").hidden=!trouble;
  $("keyHint").hidden=!!trouble;
  if(!hidden&&stalled&&!session.stalled){
    session.stalled=true;
    log("Screen","No fresh video for 4 seconds.");
    overlay("Screen updates paused","Check the selected display or screen sharing.");
    if(!session.live)session.capture.requestFrame().catch(e=>report(e.message));
  }
}

function overlay(title,copy){
  $("veil").hidden=false;
  $("veil").innerHTML=icon("monitor")+"<h1>"+escapeText(title)+"</h1><p>"+escapeText(copy)+"</p>";
}
function fitImage(){
  const canvas=$("video");
  if(!canvas.width||!canvas.height)return;
  const k=Math.min($("screen").clientWidth/canvas.width,$("screen").clientHeight/canvas.height);
  if(k>0){
    $("imageBox").style.width=canvas.width*k+"px";
    $("imageBox").style.height=canvas.height*k+"px";
  }
}
new ResizeObserver(fitImage).observe($("screen"));
function resetImage(){
  $("imageBox").hidden=true;
  $("video").width=0;
  $("pointer").hidden=true;
}
function draw(source){
  const canvas=$("video");
  if(canvas.width!==source.width||canvas.height!==source.height){
    canvas.width=source.width;canvas.height=source.height;fitImage();
  }
  canvas.getContext("2d",{alpha:false}).drawImage(source,0,0);
  $("imageBox").hidden=false;
  $("veil").hidden=true;
}
function frame(s,source){
  if(s!==session)return;
  frameCount++;
  lastFrame=now();samples.push(lastFrame);
  samples=samples.filter(t=>t>=lastFrame-5);
  if(s.stalled){s.stalled=false;log("Screen","Video resumed.");}
  if(hidden||!source)return;
  if(!s.live){draw(source);return;}
  const image=new Image();
  const version=++s.version;
  image.onload=()=>{if(session===s&&!hidden&&version===s.version)draw(image);};
  image.src="data:image/jpeg;base64,"+source;
}
function togglePreview(){
  hidden=!hidden;
  session.version++;
  session.stalled=false;
  if(session.live)session.control({op:"monitor",visible:!hidden});
  $("hide").innerHTML=icon(hidden?"blind":"eye");
  $("hide").title=hidden?"Show display preview":"Hide display preview";
  $("hide").setAttribute("aria-label",$("hide").title);
  if(hidden){resetImage();overlay("Preview hidden","The agent can still see the selected display.");}
  else overlay("Waiting for video","The next sample will appear here.");
}

function mount(s,callbacks){
  session=s;
  const output=$("display").selectedOptions[0]?.textContent;
  s.target=s.live?(output?.split(" · ")[0]||"Display #"+s.screen):"Shared "+(s.capture.track.getSettings().displaySurface||"screen");
  s.control=callbacks.control;
  s.version=0;
  const voice=s.voiceInput=voiceControls(s,{...callbacks,each,speech});
  voice.bind(document);
  frameCount=0;samples=[];lastFrame=now();
  task=new Task();hidden=false;ended="";heard="";speech("");
  chat.interrupt();chat.options("ready");view("home");
  $("hide").innerHTML=icon("eye");$("hide").title="Hide display preview";
  $("hide").setAttribute("aria-label",$("hide").title);
  overlay("Waiting for video","The first sample will appear here.");
  if(s.live)s.control({op:"monitor",visible:true});
  log("Screen",(s.live?"Live control":"Preview")+" · "+s.target);
  log("Voice",s.voice?(s.push?"Hold to talk":"Listening for “Computer”"):"Microphone off");
  chat.add("agent",s.live?"Live control is on. Focus the target window when prompted. NanoMage can return to the last verified window for follow-ups.":"Preview is ready. I can inspect your screen and propose actions without sending input.");
  render();
  const clock=setInterval(refreshTime,350);
  return {
    frame:source=>frame(s,source),pcm:voice.pcm,log:text=>log("Screen",text),
    resetHold:voice.resetHold,
    close(){
      clearInterval(clock);small.close();voice.close();
      $("talk").hidden=true;resetImage();
    }
  };
}
function closed(reason){
  const wasRunning=session&&(task.busy||inputPending);
  const wasConnected=!!session;
  session=null;hearing=false;inputPending=false;
  if(questionRow){questionRow.textContent="Question interrupted by disconnect.";questionRow=null;}
  chat.interrupt();chat.options("idle");
  task=new Task();
  ended=reason||(wasConnected?"Session ended. Screen capture and microphone released.":"");
  if(wasRunning)ended+=" Previously sent input may have taken effect.";
  if(ended){log("Screen",ended);chat.add("agent",ended);}
  $("micStatus").hidden=true;$("keyHint").hidden=false;
  heard="";speech("");render();
}
function send(text,type){
  if(!session){chat.textOnly(text);return;}
  if(type==="ask"){
    chat.busy(true);
    session.control({op:"ask",text});return;
  }
  session.voiceInput.resetHold();
  inputPending=true;
  session.replacing=type==="replace";
  session.control({op:session.replacing?"replace":"command",text});
  chat.options("busy");render();
}
function event(e){
  const s=session;
  switch(e.kind){
  case "question":
    chat.add("typed",e.text);
    questionRow=chat.add("agent","Reading the screen…");
    log("Typed","Asked a question without sending input.");break;
  case "question_busy":case "answer":
    if(questionRow)questionRow.textContent=e.text;else chat.add("agent",e.text);
    questionRow=null;chat.busy(false);chat.latest();
    log("Agent",e.failed?"Question failed.":"Replied to a question.");break;
  case "retry_unavailable":
    inputPending=false;hearing=false;s.replacing=false;
    heard="";speech("");
    chat.add(e.source,e.request);chat.add("agent",e.text);log("Agent",e.text);
    chat.options(e.waiting?"wait":task.busy?"busy":"ready");
    break;
  case "command":
    e.replace=!!s.replacing;s.replacing=false;
    inputPending=false;hearing=false;heard="";speech("");
    s.voiceInput.resetHold();task.update(e);chat.options("busy");
    chat.add(e.source,e.text);log(e.source==="voice"?"Voice":"Typed",e.text);break;
  case "phase":
    task.update(e);log("Agent",e.text);break;
  case "proposal":
    task.update(e);log("Agent","Step "+e.step+" · "+actionText(e.action));break;
  case "receipt":
    task.update(e);log("Action",[e.status,e.text_verified?"Text verified by macOS":e.reason].filter(Boolean).join(" · ").replaceAll("_"," "));break;
  case "check":
    task.update(e);log("Agent",e.status+" · "+e.text);break;
  case "wait":case "reply":case "cancelled":
    inputPending=false;hearing=false;
    s.voiceInput.resetHold();
    if(e.kind==="cancelled")speech("");
    task.update(e);chat.options(e.kind==="wait"?"wait":"ready");
    chat.add("agent",e.text);log("Agent",e.text);break;
  case "paused":case "resumed":
    task.update(e);chat.options("busy");log("Agent",e.text);break;
  case "hearing":
    if(e.interrupted&&task.state!=="paused"){
      task.update({kind:"cancelled",text:"Speech interrupted the current task."});
      log("Voice",task.note);chat.options("ready");
    }
    hearing=true;heard="";speech(e.text);
    if(e.stage)log("Voice",e.text);
    break;
  case "heard":case "continuous":case "quiet":
    hearing=false;
    heard=e.transcript||"";
    speech((heard?"Heard “"+heard+"” · ":"")+e.text);
    log("Voice",e.text);break;
  case "skipped":log("Voice",e.text);break;
  }
  render();
}

function stat(name,value){
  return '<div class="stat"><span>'+escapeText(name)+'</span><strong>'+escapeText(value)+'</strong></div>';
}
function dialog(title,html){
  $("modalTitle").textContent=title;$("content").innerHTML=html;
  if(!$("modal").open)$("modal").showModal();
}
function inspect(){
  const elapsed=now()-lastFrame;
  const recent=samples.filter(t=>now()-t<5);
  const fps=recent.length>1?(recent.length-1)/(recent.at(-1)-recent[0]):0;
  const config=session?.config;
  dialog("Session diagnostics",stat("Target",session?.target||"Disconnected")+
    stat("Latest frame",session&&frameCount?elapsed.toFixed(1)+"s ago":"—")+
    stat("Capture rate",session?fps.toFixed(1)+" fps":"—")+
    stat("Frames this session",session?frameCount+" total":"—")+
    stat("Agent",session?task.heading:"Chat only")+
    stat("Model","Mage-VL · "+modelState)+
    (config?stat("Active capture target",config.task_fps+" fps")+
      stat("Action limit",config.max_actions+" per goal")+
      stat("Burst size",Math.min(config.max_burst,config.max_actions)+" at most")+
      stat("Full reviews",config.full_reviews+" at most")+
      stat("Turn timeout",config.turn_timeout+" seconds")+
      stat("Visual prefill",config.prefill?"On":"Off")+
      (session.live?stat("Focus stability",config.focus_settle_ms+" ms"):""):"")+
    stat("Conversation context",Math.min(chat.getHistory().length,config?.history_turns??12)+" of "+(config?.history_turns??12)+" recent turns")+
    stat("Microphone",session?.voice?$("micStatus").textContent:"Off")+
    '<p>The frame count includes idle capture. Each action uses a short clip. Video and audio stay local.</p>'+
    button("details","Open activity","history","primary"));
}
function act(action){
  if($("modal").open)$("modal").close();
  switch(action){
  case "mic":
    if(!session){
      agent.setup();
      $("voice").checked=true;
      $("voice").dispatchEvent(new Event("change"));
    }else if(session.voice){
      session.muted=!session.muted;
      session.capture.mic.getAudioTracks()[0].enabled=!session.muted;
      if(session.muted&&hearing)act("stop");
      log("Voice",session.muted?"Microphone muted.":"Microphone unmuted.");
      render();
    }else act("settings");
    break;
  case "settings":
    if(!session){agent.setup();break;}
    dialog("Session settings",stat("Target",session.target)+stat("Mode",session.live?"Live control":"Preview")+
      stat("Voice",session.voice?session.push?"Hold to talk":"Hands-free":"Off")+
      '<p>To change capture or voice settings, end this session and reconnect. Unsent actions will be cancelled.</p>'+
      '<div class="row">'+button("end","End session","power","stop")+button("change","Reconnect","retry","primary")+'</div>');break;
  case "setup":agent.setup();break;
  case "change":agent.disconnect();agent.setup();break;
  case "inspect":inspect();break;
  case "details":view("history");break;
  case "compact":if(session)small.toggle(session.voiceInput);break;
  case "pause":case "resume":session?.control({op:action});break;
  case "stop":session?.voiceInput.resetHold();session?.control({op:"cancel"});break;
  case "end":agent.disconnect();break;
  case "retry":if(session&&task.retry)send("Retry","command");break;
  case "retryStep":
    if(session&&!inputPending&&task.state==="wait"&&task.retryStep){
      session.voiceInput.resetHold();
      session.control({op:"retry_step",revision:task.retryRevision});
    }
    break;
  case "respond":view("home");chat.draft(undefined,"answer");break;
  case "new":view("home");chat.draft("","command");break;
  case "exampleAsk":chat.draft("What’s visible on the screen?","ask");break;
  case "exampleTask":chat.draft("Open Chrome and go to YouTube","command");break;
  case "shortcuts":
    dialog("Workspace controls","<p>Press / to focus the conversation. Ask sends a read-only question. New task interrupts the current goal. Stop task clears the queue. Escape ends the session and releases capture.</p>"+
      (session?button("end","End session","power","stop"):""));break;
  }
}
$("dismiss").onclick=()=>$("setup").close();
$("close").onclick=()=>$("modal").close();
$("error").onclick=()=>report("");
for(const id of ["home","history","preferences"])$(id).onclick=()=>view(id);
window.addEventListener("popstate",route);
$("hide").onclick=togglePreview;
$("expand").onclick=()=>{
  if(document.fullscreenElement)document.exitFullscreen();
  else $("screen").requestFullscreen?.().catch(e=>report(e.message));
};
$("correct").onclick=()=>{chat.draft(heard,task.busy?"ask":"command");heard="";speech("");};
document.addEventListener("click",e=>{
  const b=e.target.closest("button");
  if(!b||b.disabled)return;
  if(b.dataset.action)act(b.dataset.action);
  if(b.dataset.filter){filter=b.dataset.filter;showEvents();}
});
document.addEventListener("keydown",e=>{
  if(e.key==="Escape"&&session){e.preventDefault();act("end");}
  else if(e.key==="/"&&!document.querySelector("dialog[open]")&&!e.target.matches("input,textarea,select")){
    e.preventDefault();view("home");chat.draft();
  }
});
chat.options("idle");
chat.add("agent","You can chat with me here. Start a session to share a screen or use voice commands.");
render();route();
checkModel();
window.addEventListener("focus",checkModel);
