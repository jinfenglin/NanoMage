"use strict";
const $ = id => document.getElementById(id);
if(location.hash) {
  sessionStorage.setItem("token",location.hash.slice(1));
  history.replaceState(null,"",location.pathname);
}
const token = sessionStorage.getItem("token");
let state = {state:"off"}, jobs=[], recent=[], paused=false, online=false;
let execute=true, busy=false, revision=0, listKey="", lastSession=null;
let mainTarget="", threadKey="", draftQuestion=null;
const waiting=()=>jobs.find(job=>job.state==="waiting");
let demoGoal="Open the preview, then mark it reviewed.";
const active=()=>state.state!=="off";
const ready=()=>["ready","listening","acting"].includes(state.state) && state.session_id;
const windows = new Map([["demo","NanoMage demo"]]);
let windowInfo=[],displayInfo=[],focusTarget=null;
const isScreen = value=>String(value).startsWith("screen:");
const label = s=>s.replaceAll("_"," ").replace(/^./,c=>c.toUpperCase());
const outcome = {
  no_remaining_work:"No further actions requested",
  invalid_plan:"Invalid or stale execution plan",
  text_mismatch:"Stopped · text did not match",
  text_focus_unconfirmed:"Stopped · text field unconfirmed",
  revision_failed:"Step unconfirmed · revision rejected",
  plan_changed:"Plan edited · proposal discarded",
  answered:"Answered", waiting:"Needs an answer",
  dry_run:"Preview only", model_reports_done:"Video suggests completion", verified:"Verified",
  unfocused:"Target wasn't focused", focus_lost:"Focus lost", no_visible_change:"No change detected after input",
  user_intervened:"User input detected · automatic focus recovery stopped",
  control_not_found:"Control not found · no click sent", goal_unconfirmed:"Goal unconfirmed",
  operation_blocked:"Operation blocked", noop:"Mage-VL returned no usable action", cancelled:"Canceled",
  address_disabled:"Restart the dashboard in Live control",
  keyboard_required:"Restart the dashboard in Live control to use shortcuts",
  invalid_address:"Enter a web address such as youtube.com or an HTTP(S) URL without credentials",
  address_unconfirmed:"Address bar focus unconfirmed · typing blocked",
  recipient_changed:"Input blocked · check window focus",
  partial:"Input interrupted partway through",
  hold_timeout:"Mouse hold expired · button released",
  address_typed_only:"Address typing requires a typed command",
  focus_browser:"No supported browser active · no input sent",
  focus_timeout:"Window did not receive focus · no input sent",
  focus_unavailable:"Window unavailable or outside target · no input sent",
  focus_dashboard:"Dashboard still active · no input sent",
  browser_off_display:"Browser outside selected display · no input sent",
  browser_wrong_window:"Different window active · no input sent",
  browser_changed:"Browser changed · task stopped",
  address_noop:"Mage-VL did not propose typing · check the visible address bar",
  repeated_action:"Repeated action", step_limit:"Action limit", screen_changed:"Stale frame · input blocked",
  control_unconfirmed:"Click outside expected control · input blocked",
  interrupted:"Interrupted", dispatched:"Sent", checking:"Checking"
};
const inputReasons = {
  front_window_changed:"Front window changed",
  title_changed:"Window title changed",
  bounds_changed:"Window moved or resized",
  recipient_changed:"Window focus unconfirmed",
  no_foreground_window:"No active window detected",
  dashboard_focused:"Dashboard still has focus",
  outside_display:"Active window outside selected display",
  starting_window_changed:"Selected window lost focus",
  shortcut_unavailable:"System shortcut unavailable",
  focus_not_transferred:"Keyboard focus did not move",
  text_focus_unconfirmed:"Text field unconfirmed",
  text_control_changed:"Focused field changed",
  focus_lost:"Focus lost",
  modifier_held:"Modifier key held",
  escape_pressed:"Escape pressed",
  native_interrupted:"Native input interrupted",
  interrupted:"Command interrupted",
  timeout:"Time limit reached",
  display_changed:"Display changed"
};
const focusReasons = {
  focus_browser:"Waiting for Chrome, Edge, Firefox or Safari.",
  focus_dashboard:"The NanoMage dashboard is still active.",
  browser_off_display:"The active browser is outside the selected display or spans displays.",
  browser_wrong_window:"A different browser window is active."
};
function focusInstruction(target){
  return isScreen(target)
    ?"Click the title bar of a browser window fully on display #"+String(target).slice(7)+"."
    :"Switch to window #"+target+" and select a tab other than NanoMage.";
}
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
      const why=data.ended?.session_id===lastSession?data.ended.reason:"session_ended";
      recent=jobs.map(j=>({...j,state:"finished",result:why})).concat(recent);
      notice(({expired:"Session time limit reached. You can choose Until stopped for the next session.",
        worker_error:"The worker exited with an error. Check the selected target and permissions.",
        session_ended:"The worker exited without reporting a reason."})[why]);
      execute=true;
      $("mode").value="live";
      $("voice").checked=false;
      if(mainTarget&&windows.has(mainTarget))$("target").value=mainTarget;
      $("focusWindow").value="";
    }
    state=next;
    demoGoal=data.demoGoal;
    online=true;
    jobs=data.jobs.filter(j=>["queued","running","waiting"].includes(j.state));
    paused=data.paused;
    render();
  }catch(error){
    if(id!==revision)return;
    online=false;
    if(error.message.includes("private link"))notice(error.message);
    render();
  }
}
function focusChoices(target,keep=false){
  const select=$("focusWindow");
  const selected=keep?select.value:"";
  const display=displayInfo.find(s=>"screen:"+s.id===target);
  const choices=[new Option("No automatic switch","")];
  for(const w of windowInfo){
    if(!w.pid||!w.bounds||w.title?.toLowerCase().includes("nanomage · control center"))continue;
    if(display){
      const [x,y,width,height]=w.bounds,[left,top,dw,dh]=display.bounds;
      if(x<left||y<top||x+width>left+dw||y+height>top+dh)continue;
    }else if(String(w.id)!==target)continue;
    choices.push(new Option(windows.get(String(w.id)),w.id+"@"+w.pid));
  }
  select.replaceChildren(...choices);
  if(selected&&choices.some(o=>o.value===selected))select.value=selected;
  if(selected&&!select.value)notice("The previous window is unavailable. Choose a new window for Focus on send.");
  focusTarget=target;
}
async function loadWindows(){
  try{
    const [displays,found]=await Promise.all([api("screens"),api("windows").catch(error=>{notice(error.message);return [];})]);
    const primary=displays.find(s=>s.primary||s.name==="Main display")||displays.find(s=>s.bounds[0]===0&&s.bounds[1]===0);
    mainTarget=primary?"screen:"+primary.id:"";
    windowInfo=found;
    displayInfo=displays;
    const current=$("target").value;
    windows.clear();
    windows.set("demo","NanoMage demo");
    const screenGroup=node("optgroup"),windowGroup=node("optgroup");
    screenGroup.label=displays.length?"Screens":"No active screens";
    if(!displays.length)screenGroup.append(new Option("Wake the display and refresh targets","",false,false));
    screenGroup.disabled=!displays.length;
    windowGroup.label="Windows";
    for(const s of displays){
      const key="screen:"+s.id;
      const [x,y,w,h]=s.bounds;
      windows.set(key,s.name+" #"+s.id+" · "+w+" × "+h+" ("+x+", "+y+")");
      screenGroup.append(new Option(windows.get(key),key));
    }
    for(const w of found){
      windows.set(String(w.id),w.app+" #"+w.id+(w.title?" · "+w.title:""));
      windowGroup.append(new Option(windows.get(String(w.id)),String(w.id)));
    }
    $("target").replaceChildren(new Option("NanoMage demo","demo"),screenGroup,windowGroup);
    $("target").value=windows.has(current)?current:mainTarget||"demo";
    focusChoices($("target").value,current===$("target").value);
    render();
  }catch(e){notice(e.message);}
}
const idleOptions=()=>({
  target:$("target").value==="demo"||isScreen($("target").value) ? $("target").value : Number($("target").value),
  duration:Number($("duration").value),
  planner:$("planner").value,
  diagnostics:$("diagnostics").checked,diagnostic_frames:$("diagnosticFrames").checked,
  mode:execute?"live":"preview",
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
      if(options.planner!=="memory"&&!confirm("Share goals, corrections, plan text and recent screen summaries with the configured "+options.planner+" planner for complex tasks and recovery? API charges may apply. Video and microphone audio stay local."))return;
      if(options.microphone &&
          !confirm("Start the local microphone "+(options.duration?"for up to "+(options.duration/60)+" minutes":"until you stop the session")+"?"))return;
      const data=await api("start",options);
      if(extra.focus&&!data.focus_on_send)throw Error("Command held. Restart the session and dashboard to enable Focus on send.");
      sid=data.session_id;
    }
    if(op!=="start")await api(op,{...extra,session:sid});
    if(op==="submit"||op==="answer"){
      $("goal").value="";
      draftQuestion=null;
    }
  }catch(e){notice(e.message);}
  finally{
    busy=false;
    await refresh();
  }
}
let followLatest=true;
$("thread").addEventListener("scroll",()=>{
  const log=$("thread");
  followLatest=log.scrollHeight-log.scrollTop-log.clientHeight<55;
});
new ResizeObserver(()=>{
  const log=$("thread");
  if(followLatest&&!log.hidden)log.scrollTop=log.scrollHeight;
}).observe($("thread"));
function drawConversation(){
  const turns=[];
  for(const job of [...recent,...jobs]){
    turns.push({role:"user",text:job.goal,source:job.source,at:job.created});
    turns.push(...(job.turns||[]));
    if(job.state==="cancelled"||job.state==="finished"&&!job.turns?.length){
      turns.push({role:"assistant",text:outcome[job.result]||label(job.result||job.state),at:job.turns?.at(-1)?.at||job.created});
    }
    if(job.state==="running"){
      turns.push({role:"assistant",text:(state.phase||"Working")+"…",kind:"pending",at:Infinity});
    }
  }
  turns.sort((a,b)=>a.at-b.at);
  const key=JSON.stringify(turns);
  if(key===threadKey)return;
  threadKey=key;
  const thread=$("thread");
  $("welcome").hidden=!!turns.length;
  thread.hidden=!turns.length;
  followLatest=followLatest||!!waiting()||turns.at(-1)?.role==="user"||!turns.length;
  const rows=turns.map(turn=>{
    const you=turn.role==="user";
    const row=node("article",null,"message "+turn.role+" "+(turn.kind||""));
    const title=node("div",null,"messageTitle");
    if(!you)title.append(node("span","N","avatar"));
    title.append(node("span",you?(turn.source==="voice"?"You · Voice":"You"):"NanoMage"));
    if(Number.isFinite(turn.at))title.append(node("time",new Date(turn.at*1000).toLocaleTimeString([],{hour:"numeric",minute:"2-digit"})));
    row.append(title,node("div",turn.text,"messageText"));
    return row;
  });
  thread.replaceChildren(...rows);
  if(followLatest)thread.scrollTop=thread.scrollHeight;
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
  }else{
    const save=node("button","Remember","link");
    save.onclick=()=>rememberJob(job);
    line.append(save);
  }
  box.append(line);
  const info=node("div",null,"badges");
  const value=job.result||(job.parent&&job.state==="queued"?"message_pending":job.state);
  const tone=running?"running":!done||value==="model_reports_done"?"":(["dry_run","verified","answered"].includes(value)?"good":"bad");
  info.append(node("span",running?(state.phase||"Running"):(outcome[value]||label(value)),"badge "+tone));
  if(running && state.step)info.append(node("span","Step "+state.step));
  if(job.conversation_revision>1)info.append(node("span","Turn "+job.conversation_revision));
  info.append(node("span",label(job.source)),node("time",new Date(job.created*1000).toLocaleTimeString()));
  if(job.focus_window)info.append(node("span","Window #"+job.focus_window));
  box.append(info);
  if(done && (Object.hasOwn(focusReasons,value)||["focus_unavailable","focus_timeout"].includes(value))){
    const help=node("div",null,"focusHelp");
    help.append(node("span",job.focus_window?"Check Focus on send and resume the queue before trying again.":"Send the original command again, then switch to the browser yourself."));
    const reuse=node("button","Reuse command","link");
    reuse.onclick=()=>{
      if($("goal").value.trim() && $("goal").value!==job.goal)return notice("Finish or clear your draft before reusing a command.");
      $("goal").value=job.goal;
      $("goal").focus();
      render();
    };
    help.append(reuse);
    box.append(help);
  }
  if(job.plan){
    const plan=node("div",null,"executionPlan");
    const {completed,pending,revision,path}=job.plan;
    plan.append(node("strong","Execution plan · revision "+revision));
    if(job.plan.goal_status)plan.append(node("span","Goal "+label(job.plan.goal_status),"goalState"));
    if(job.plan.success_criteria?.length)plan.append(node("div",job.plan.success_criteria.join(" · "),"criteria"));
    const list=node("ol");
    for(const [i,step] of [...completed,...pending].entries()){
      const finished=i<completed.length;
      const item=node("li",null,finished?"completed":running&&i===completed.length?"current":"");
      const objective=node("div",step.task);
      if(step.expected_result)objective.append(node("small","Expected · "+step.expected_result));
      item.append(node("span",finished?"✓":String(i+1)),objective);
      list.append(item);
    }
    plan.append(list);
    if(job.plan.recovery)plan.append(node("div","Recovery · "+job.plan.recovery,"recovery"));
    plan.append(node("code",path));
    box.append(plan);
  }
  if(job.actions.length){
    const actions=node("div",null,"actions");
    for(const a of job.actions){
      const detail=node("div",null,"action");
      const where=a.x!=null?" · "+Math.round(a.x*100)+"%, "+Math.round(a.y*100)+"%":"";
      const scroll=a.lines?" · "+a.lines+" lines":a.dy!=null?" · right "+a.dx+", down "+a.dy:"";
      const extra=a.keys?a.keys.join(" + ").toUpperCase():a.key||a.app||(a.ms?a.ms+" ms":"");
      const end=a.to_x!=null?" → "+Math.round(a.to_x*100)+"%, "+Math.round(a.to_y*100)+"%":"";
      const status=a.state==="checking" && done?"unconfirmed":a.state;
      const good=["dry_run","dispatched"].includes(status)&&!["uncertain","unchanged"].includes(a.verdict);
      const review=a.step_status?" · "+label(a.step_status)+" · Check "+a.attempt:
        a.verdict?" · VLM "+(a.first_verdict?a.first_verdict+" → ":"")+a.verdict:"";
      const count=a.characters_sent!=null?" · "+a.characters_sent+"/"+a.characters_total+" characters posted":"";
      const target=a.recipient_app||(a.recipient_pid?"PID "+a.recipient_pid:"");
      const field={matched:"Text matched the focused field",mismatch:"Field text did not match",unavailable:"Field readback unavailable"}[a.field_check];
      const posted=a.op==="type"&&status==="dispatched"?"Posted":outcome[status]||label(status);
      const receipt=a.reason?(inputReasons[a.reason]||label(a.reason)):posted+(a.scope==="system"?" · System":"");
      detail.append(node("span",label(a.op)+where+end+scroll+(extra?" · "+extra:"")+count+(target?" · "+target:"")),
        node("span",receipt+review,"badge "+(good?"good":"bad")));
      actions.append(detail);
      if(field)actions.append(node("div",field,"evidence"));
      if(a.evidence)actions.append(node("div","Check · "+a.evidence,"evidence"));
      if(a.goal_evidence&&a.goal_status!=="incomplete")actions.append(node("div","Goal · "+a.goal_evidence,"evidence"));
    }
    box.append(actions);
  }
  return box;
}
function displayTime(){
  const remaining=Math.max(0,Math.ceil((state.expires||0)-Date.now()/1000));
  $("timer").textContent=online&&active()&&state.expires ? Math.floor(remaining/60)+":"+String(remaining%60).padStart(2,"0")+" left":ready()?"Until stopped":"";
  if(state.phase==="Waiting for browser"){
    const seconds=Math.max(0,Math.ceil(state.focus_until-Date.now()/1000));
    $("notice").hidden=false;
    $("notice").textContent=(focusReasons[state.focus_issue]||"")+" "+focusInstruction(state.target)+" NanoMage will continue automatically. "+seconds+"s left.";
  }else if(state.phase==="Prepare display"){
    $("notice").hidden=false;
    $("notice").textContent="Hide the dashboard. Observing the selected screen in "+Math.max(0,Math.ceil(state.focus_until-Date.now()/1000))+"s.";
  }else if(state.phase==="Waiting for target focus"){
    $("notice").hidden=false;
    $("notice").textContent="Switch back to the original window to continue, or send another message.";
  }else if(state.phase==="Returning focus"){
    $("notice").hidden=false;
    $("notice").textContent="Bringing window #"+state.focus_target+" forward…";
  }else if(state.phase==="Focus the target window"){
    $("notice").hidden=false;
    const why=state.focus_issue==="focus_permission"?"Automatic focus needs Accessibility access. ":"";
    $("notice").textContent=why+"Switch to window #"+(state.focus_target||state.target)+" within "+Math.max(0,Math.ceil(state.focus_until-Date.now()/1000))+"s to begin.";
  }else{
    const reason={partial:"Input stopped partway through. Check the result before resuming. Resume only runs pending commands.",user_intervened:"Input detected. Check the focused window before resuming.",focus_lost:"Window lost focus.",browser_changed:"The active browser changed. Check the selected target.",recipient_changed:"Choose a window on the selected display under Focus on send. Resume only runs pending commands.",display_changed:"Display moved or disconnected. Select the display again.",window_changed:"Window changed.",task_failed:"Task failed. Check the target.",permission_denied:"Input permission denied."}[state.last];
    $("notice").textContent=paused?"Queue paused. "+(reason||"Resume to run pending commands. You can still ask questions."):"";
    $("notice").hidden=!paused;
  }
}
function render(){
  const current=active(), running=state.state==="acting", pending=waiting();
  const draftChanged=$("goal").value.trim() && draftQuestion!==null && draftQuestion!==(pending?.question_id||"");
  const idle=!current&&online&&!busy;
  const control=$("goal").value.trim().startsWith("/");
  const canSubmit=online&&!busy&&(control||(!draftChanged&&(!current||ready())&&(pending||jobs.length<12)&&$("target").value));
  $("connection").classList.toggle("online",online);
  $("connection").lastElementChild.textContent=online?"Connected locally":"Disconnected";
  $("settings").disabled=!idle;
  if(current && state.target!=null){
    const value=String(state.target);
    if(![...$("target").options].some(o=>o.value===value))$("target").add(new Option("Window #"+value,value));
    $("target").value=value;
    execute=!!state.execute;
    $("voice").checked=state.microphone!==false;
    $("mode").value=execute?"live":"preview";
    $("planner").value=state.planner||"memory";
    $("diagnostics").checked=!!state.diagnostics;
    $("diagnosticFrames").checked=!!state.diagnostic_frames;
    if(state.duration!==undefined)$("duration").value=String(state.duration);
    if(state.max_steps){
      if(![...$("steps").options].some(o=>o.value===String(state.max_steps)))$("steps").add(new Option(state.max_steps,state.max_steps));
      $("steps").value=state.max_steps;
    }
  }
  const target=$("target").value, demo=target==="demo", mic=$("voice").checked;
  if(focusTarget!==target)focusChoices(target);
  const focusEnabled=execute&&!demo&&(!current||state.focus_on_send);
  $("focusPicker").hidden=!focusEnabled;
  $("focusWindow").disabled=$("refreshFocus").disabled=busy||!online;
  if(!focusEnabled)$("focusWindow").value="";
  const focusValue=$("focusWindow").value;
  $("focusWindow").classList.toggle("chosen",!!focusValue);
  $("focusWindow").title=$("focusWindow").selectedOptions[0]?.text||"";
  const targetName=demo?"NanoMage demo":(windows.get(target)||"Window #"+target).split(" · ")[0];
  $("target").title=windows.get(target)||targetName;
  $("destination").textContent=targetName+" · "+(execute?"Live control":"Preview");
  $("destination").classList.toggle("live",execute);
  $("mode").classList.toggle("live",execute);
  $("modeHelp").textContent=!execute?"Preview one proposal without sending input.":
    demo?"Actions stay inside the demo window.":
    current&&!state.interactive?"This worker uses earlier settings. Restart it to enable conversation.":
    current&&!state.allow_keyboard?"This worker has limited actions. Start a new live session for full control.":
    isScreen(target)?"NanoMage uses the mouse and keyboard across visible apps. Hold Escape to stop.":
    "Mouse and keyboard enabled for this window. Hold Escape to stop.";
  $("suggestions").hidden=demo;
  $("plannerHelp").textContent=current&&state.planner_status ? state.planner_status :
    $("planner").value==="memory" ? "Local memory only. No planner API calls." :
    "Text-only review for complex tasks and recovery. API charges may apply.";
  $("voiceHelp").textContent=mic?(current?"Wake phrase · “"+(state.wake||"computer")+"”":"Ask for microphone access on start."):"Microphone off. Type to control NanoMage.";
  const good=online && ready();
  $("status").textContent=!online?"Unknown":busy&&!current?"Starting":pending?"Your turn":state.state==="off"?"Stopped":label(state.state);
  $("status").className="pill"+(running?" working":good?" ready":"");
  $("signal").className=running?"busy":good&&mic?"live":"";
  $("stage").textContent=!online?"Waiting for server":pending?"Waiting for your reply":state.phase||({
    off:"No active session", ready:"Ready for text", listening:"Listening for speech",
    starting:"Starting session…", stopping:"Stopping…",acting:"Working…"
  }[state.state]||"");
  $("start").hidden=current;
  $("start").disabled=!idle||!target;
  $("stopSession").hidden=!current;
  $("stopSession").disabled=!online||state.state==="stopping";
  $("sessionHint").textContent=!online?"Reconnect to check the session.":current?
    (state.pid?"PID "+state.pid+" · Stop to change settings":"Opening worker…"):"You can also start by sending a command.";
  $("submit").disabled=!canSubmit||!$("goal").value.trim();
  $("submit").firstElementChild.textContent=busy?"Working…":control?"Run control":pending?"Send answer":current?"Send":"Start & send";
  $("goal").placeholder=pending?"Answer or ask a follow-up…":demo?demoGoal:running?"Ask about progress or change the task…":"Ask a question or describe a task…";
  $("replyBar").hidden=!pending;
  $("dismissQuestion").disabled=busy||!ready()||!online;
  $("composer").classList.toggle("replying",!!pending);
  $("example").hidden=!!pending;
  $("example").textContent=demo?"Use demo goal":"Use example";
  $("hint").textContent=draftChanged&&!control?"The conversation changed. Clear your draft before replying to avoid sending it to a different task.":
    control?"Use /pause, /resume, /cancel, /clear or /stop.":
    pending?"Your answer continues the same task. Cancel it to start a different request.":
    paused?"The queue is paused. You can still ask what happened.":
    focusValue?"NanoMage will try to bring window #"+focusValue.split("@")[0]+" forward before acting.":
    isScreen(target)?"Keep this panel off the target display. Use Focus on send to switch windows automatically.":
    execute&&!demo?"Choose Focus on send or switch to the selected window yourself.":
    "Type a goal or / for queue controls.";
  drawConversation();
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
$("mode").onchange=()=>{execute=$("mode").value==="live";render();};
$("refreshWindows").onclick=()=>{notice("");loadWindows();};
$("refreshFocus").onclick=$("refreshWindows").onclick;
$("focusWindow").onchange=render;
for(const id of ["voice","target","filter","planner"])$(id).onchange=render;
$("goal").oninput=()=>{
  if(!$("goal").value.trim())draftQuestion=null;
  else if(draftQuestion===null)draftQuestion=waiting()?.question_id||"";
  render();
};
$("dismissQuestion").onclick=()=>{
  const pending=waiting();
  if(pending)change("cancel",{id:pending.id});
};
$("goal").onkeydown=e=>{
  if(e.key==="Enter"&&!e.shiftKey&&!e.isComposing){e.preventDefault();$("composer").requestSubmit();}
};
$("composer").onsubmit=e=>{
  e.preventDefault();
  const goal=$("goal").value.replace(/[\r\n\t]+/g," ").trim();
  if(!goal||$("submit").disabled)return;
  if(!goal.startsWith("/")){
    const pending=waiting(), focus=$("focusWindow").value;
    if(pending&&/^(cancel|cancel task|never ?mind|stop)[.!]?$/i.test(goal)){
      $("goal").value="";
      draftQuestion=null;
      return change("cancel",{id:pending.id});
    }
    const body=pending?{id:pending.id,question_id:pending.question_id,text:goal}:{goal};
    if(focus){
      const [id,pid]=focus.split("@").map(Number);
      body.focus={id,pid};
    }
    return change(pending?"answer":"submit",body);
  }
  const op=goal.slice(1).toLowerCase();
  if(!["pause","resume","cancel","clear","stop"].includes(op))return notice("Use /pause, /resume, /cancel, /clear or /stop.");
  if(!active())return notice("There is no active session.");
  const job=waiting()||jobs.find(j=>j.state==="running");
  if(op==="cancel"&&!job)return notice("No command is currently running.");
  $("goal").value="";
  draftQuestion=null;
  change(op,op==="cancel"?{id:job.id}:{});
};
$("example").onclick=()=>{
  $("goal").value=$("target").value==="demo"?demoGoal:"Type hello world in the browser URL";
  draftQuestion="";
  $("goal").focus();
  render();
};
for(const chip of $("suggestions").children)chip.onclick=()=>{
  $("goal").value=chip.dataset.goal;
  draftQuestion="";
  $("goal").focus();
  render();
};
$("pauseQueue").onclick=()=>change(paused?"resume":"pause");
$("clear").onclick=()=>change("clear");
refresh().then(loadWindows);
setInterval(refresh,500);
