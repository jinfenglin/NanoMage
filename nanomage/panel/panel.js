"use strict";
const $ = id => document.getElementById(id);
if(location.hash) {
  sessionStorage.setItem("token",location.hash.slice(1));
  history.replaceState(null,"",location.pathname);
}
const token = sessionStorage.getItem("token");
let state = {state:"off"}, jobs=[], recent=[], paused=false, online=false;
let execute=false, busy=false, revision=0, listKey="", lastSession=null;
let demoGoal="Open the preview, then mark it reviewed.";
const active=()=>state.state!=="off";
const ready=()=>["ready","listening","acting"].includes(state.state) && state.session_id;
const windows = new Map([["demo","NanoMage demo"]]);
const label = s=>s.replaceAll("_"," ").replace(/^./,c=>c.toUpperCase());
const outcome = {
  dry_run:"Preview only", model_reports_done:"Model reports done", verified:"Verified",
  unfocused:"Target wasn't focused", focus_lost:"Focus lost", no_visible_change:"No visible change",
  operation_blocked:"Operation blocked", noop:"No action", cancelled:"Canceled",
  repeated_action:"Repeated action", step_limit:"Action limit", screen_changed:"Screen changed",
  interrupted:"Interrupted", dispatched:"Sent", checking:"Checking"
};
const icon=name=>{
  const svg=document.createElementNS("http://www.w3.org/2000/svg","svg");
  const use=document.createElementNS(svg.namespaceURI,"use");
  use.setAttribute("href","#"+name);
  svg.append(use);
  return svg;
};
const node=(tag,text,cls="")=>{
  const n=document.createElement(tag);
  n.className=cls;
  if(text!=null)n.textContent=text;
  return n;
};
function notice(text){
  $("alert").hidden=!text;
  $("alert").textContent=text||"";
}
async function api(op,body){
  const options={headers:{"X-NanoMage":token||""},cache:"no-store"};
  if(body){
    options.method="POST";
    options.headers["Content-Type"]="application/json";
    options.body=JSON.stringify(body);
  }
  const response=await fetch("/api/"+op,options);
  const data=await response.json();
  if(!response.ok)throw Error(data.error||"Request failed");
  return data;
}
async function refresh(){
  const id=++revision;
  try{
    const data=await api("state");
    if(id!==revision)return;
    const next=data.session;
    if(next.session_id && next.session_id!==lastSession) {
      recent=[];
      lastSession=next.session_id;
    }
    if(next.session_id) {
      recent=data.jobs.filter(j=>["cancelled","finished"].includes(j.state)).reverse();
    } else if(next.state==="off" && active()){
      recent=jobs.map(j=>({...j,state:"finished",result:"session_ended"})).concat(recent);
    }
    state=next;
    demoGoal=data.demoGoal;
    online=true;
    jobs=data.jobs.filter(j=>["queued","running"].includes(j.state));
    paused=data.paused;
    render();
  }catch(error){
    if(id!==revision)return;
    online=false;
    if(error.message.includes("private link"))notice(error.message);
    render();
  }
}
async function loadWindows(){
  try{
    const found=await api("windows");
    const current=$("target").value;
    windows.clear();
    windows.set("demo","NanoMage demo");
    for(const w of found)windows.set(String(w.id),w.app+" #"+w.id+(w.title?" · "+w.title:""));
    $("target").replaceChildren(...[...windows].map(([v,k])=>new Option(k,v)));
    if(windows.has(current))$("target").value=current;
    render();
  }catch(e){notice(e.message);}
}
const idleOptions=()=>({
  target:$("target").value==="demo" ? "demo" : Number($("target").value),
  steps:Number($("steps").value),execute,microphone:$("voice").checked
});
async function change(op,extra={}){
  if(busy||!online)return;
  const session=state.session_id;
  const options=idleOptions();
  busy=true;
  notice("");
  render();
  try{
    let sid=session;
    if(op==="start" || (op==="submit" && !active())){
      if(options.execute && options.target!=="demo" &&
          !confirm("Enable real clicks and scrolling in window #"+options.target+"? This can change the app."))return;
      if(options.microphone &&
          !confirm("Start listening through the microphone for up to 10 minutes? Speech is processed locally."))return;
      const data=await api("start",options);
      sid=data.session_id;
    }
    if(op!=="start")await api(op,{...extra,session:sid});
    if(op==="submit")$("goal").value="";
  }catch(e){notice(e.message);}
  finally{
    busy=false;
    await refresh();
  }
}
function jobRow(job,done){
  const running=job.state==="running";
  const box=node("article",null,"job"+(running?" active":""));
  const line=node("div",null,"row");
  const title=node("div",null,"jobTitle");
  title.append(icon(job.source==="voice"?"mic":"keys"),node("span",job.goal));
  line.append(title);
  if(!done){
    const cancel=node("button",null,"cancel");
    cancel.title=running?"Cancel current command":"Remove queued command";
    cancel.setAttribute("aria-label",cancel.title);
    cancel.append(icon("cross"));
    cancel.disabled=busy||!online;
    cancel.onclick=()=>change("cancel",{id:job.id});
    line.append(cancel);
  }
  box.append(line);
  const info=node("div",null,"badges");
  const value=job.result||job.state;
  const tone=running?"running":!done?"":(["dry_run","verified","model_reports_done"].includes(value)?"good":"bad");
  info.append(node("span",running?(state.phase||"Running"):(outcome[value]||label(value)),"badge "+tone));
  if(running && state.step)info.append(node("span","Step "+state.step));
  info.append(node("span",label(job.source)),node("time",new Date(job.created*1000).toLocaleTimeString()));
  box.append(info);
  if(job.actions.length){
    const actions=node("div",null,"actions");
    for(const a of job.actions){
      const detail=node("div",null,"action");
      const where=a.x!=null?" · "+Math.round(a.x*100)+"%, "+Math.round(a.y*100)+"%":"";
      const scroll=a.lines?" · "+a.lines+" lines":"";
      const status=a.state==="checking" && done?"unconfirmed":a.state;
      detail.append(node("span",label(a.op)+where+scroll),
        node("span",outcome[status]||label(status),"badge "+(["dry_run","dispatched"].includes(status)?"good":"")));
      actions.append(detail);
    }
    box.append(actions);
  }
  return box;
}
function displayTime(){
  const remaining=Math.max(0,Math.ceil((state.expires||0)-Date.now()/1000));
  $("timer").textContent=online&&active()&&state.expires ? Math.floor(remaining/60)+":"+String(remaining%60).padStart(2,"0")+" left":"";
  if(state.phase==="Focus the target window"){
    $("notice").hidden=false;
    $("notice").textContent="Switch to window #"+state.target+" within "+Math.max(0,Math.ceil(state.focus_until-Date.now()/1000))+"s to begin.";
  }else{
    $("notice").textContent=paused?"Queue paused. The current command may finish.":"";
    $("notice").hidden=!paused;
  }
}
function render(){
  const current=active(), running=state.state==="acting";
  const idle=!current&&online&&!busy;
  const canSubmit=online&&!busy&&(!current||ready())&&jobs.length<12;
  $("connection").classList.toggle("online",online);
  $("connection").lastElementChild.textContent=online?"Connected locally":"Disconnected";
  $("settings").disabled=!idle;
  if(current && state.target!=null){
    const value=String(state.target);
    if(![...$("target").options].some(o=>o.value===value))$("target").add(new Option("Window #"+value,value));
    $("target").value=value;
    execute=!!state.execute;
    $("voice").checked=state.microphone!==false;
    if(state.max_steps){
      if(![...$("steps").options].some(o=>o.value===String(state.max_steps)))$("steps").add(new Option(state.max_steps,state.max_steps));
      $("steps").value=state.max_steps;
    }
  }
  const target=$("target").value, demo=target==="demo", mic=$("voice").checked;
  const targetName=demo?"NanoMage demo":(windows.get(target)||"Window #"+target).split(" · ")[0];
  $("target").title=windows.get(target)||targetName;
  $("destination").textContent=targetName+" · "+(execute?"Execute":"Preview");
  $("preview").setAttribute("aria-pressed",!execute);
  $("execute").setAttribute("aria-pressed",execute);
  $("modeHelp").textContent=!execute?"Show the next action without sending input.":demo?"Clicks stay inside the disposable demo window.":"Real clicks and scrolling in the selected window.";
  $("voiceHelp").textContent=mic?(current?"Wake phrase · “"+(state.wake||"computer")+"”":"Ask for microphone access on start."):"Microphone off. Type to control NanoMage.";
  const good=online && ready();
  $("status").textContent=!online?"Unknown":busy&&!current?"Starting":state.state==="off"?"Stopped":label(state.state);
  $("status").className="pill"+(running?" working":good?" ready":"");
  $("signal").className=running?"busy":good&&mic?"live":"";
  $("stage").textContent=!online?"Waiting for server":state.phase||({
    off:"No active session", ready:"Ready for text", listening:"Listening for speech",
    starting:"Starting session…", stopping:"Stopping…",acting:"Working…"
  }[state.state]||"");
  $("start").hidden=current;
  $("start").disabled=!idle;
  $("stopSession").hidden=!current;
  $("stopSession").disabled=!online||state.state==="stopping";
  $("sessionHint").textContent=!online?"Reconnect to check the session.":current?
    (state.pid?"PID "+state.pid+" · Stop to change settings":"Opening worker…"):"You can also start by sending a command.";
  $("submit").disabled=!canSubmit||!$("goal").value.trim();
  $("submit").firstElementChild.textContent=busy?"Working…":current?"Add to queue":"Start & send";
  $("goal").placeholder=demo?demoGoal:"Describe a task for "+targetName+"…";
  $("example").textContent=demo?"Use demo goal":"Use example";
  $("hint").textContent=current&&!state.session_id?"Restart this older listener to enable typing.":
    execute&&!demo?"After sending, switch to the selected window. Leave it focused during execution.":"";
  $("count").textContent=jobs.length;
  $("pauseQueue").disabled=!ready()||!online||busy;
  $("pauseQueue").lastElementChild.textContent=paused?"Resume":"Pause";
  $("pauseQueue").firstElementChild.firstElementChild.setAttribute("href",paused?"#play":"#pause");
  $("clear").disabled=!online||!jobs.length||busy;
  $("empty").hidden=jobs.length>0;
  const key=JSON.stringify([jobs,recent,state.phase,state.step,$("filter").value,online,busy]);
  if(key!==listKey){
    listKey=key;
    $("queue").replaceChildren(...jobs.map(j=>jobRow(j,false)));
    const done=recent.filter(j=>!$("filter").value||j.source===$("filter").value);
    $("recent").replaceChildren(...done.map(j=>jobRow(j,true)));
    $("noHistory").hidden=done.length>0;
  }
  displayTime();
}
for(let i=0;i<48;i++){
  const line=node("i");
  line.style.setProperty("--h",Math.round(9+Math.abs(Math.sin(i*.52)*Math.cos(i*.13))*33)+"px");
  line.style.animationDelay=(-i*.09)+"s";
  $("signal").append(line);
}
$("start").onclick=()=>change("start");
$("stopSession").onclick=async()=>{
  try{await api("stop",{session:state.session_id});await refresh();}
  catch(e){notice(e.message);}
};
$("preview").onclick=()=>{execute=false;render();};
$("execute").onclick=()=>{execute=true;render();};
$("refreshWindows").onclick=()=>{notice("");loadWindows();};
$("voice").onchange=$("target").onchange=$("filter").onchange=render;
$("goal").oninput=render;
$("goal").onkeydown=e=>{
  if(e.key==="Enter"&&!e.shiftKey&&!e.isComposing){e.preventDefault();$("composer").requestSubmit();}
};
$("composer").onsubmit=e=>{
  e.preventDefault();
  const goal=$("goal").value.replace(/\s+/g," ").trim();
  if(goal&&!$("submit").disabled)change("submit",{goal});
};
$("example").onclick=()=>{
  $("goal").value=$("target").value==="demo"?demoGoal:"Scroll down one page";
  $("goal").focus();
  render();
};
$("pauseQueue").onclick=()=>change(paused?"resume":"pause");
$("clear").onclick=()=>change("clear");
refresh().then(loadWindows);
setInterval(refresh,500);
