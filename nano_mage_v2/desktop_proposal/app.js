// An isolated interaction study. All data is illustrative and stays in this tab.
const $=id=>document.getElementById(id);
document.querySelectorAll("[data-icon]").forEach(el=>el.innerHTML=icons[el.dataset.icon]);
document.querySelector(".wave").innerHTML="<b></b>".repeat(7);
const cases={checking:"In progress",ask:"Clarification",miss:"Missed voice",timeout:"Timeout",done:"Complete"};
const phases=["opening","focusing","typing","checking","entering","done"];
const labels=["Open Chrome","Focus the address bar","Type youtube.com","Press Return"];
const keys=["","⌘ L","","↵"];
const verified=["Chrome is open","Address bar focused","Address verified","YouTube is visible"];
const run={
  opening:[0,"start","Opening Chrome","Checking the desktop",1],
  focusing:[1,"opened","Focusing address bar","Checking keyboard focus",3],
  typing:[2,"focused","Entering the address","Typing in Chrome",6],
  checking:[2,"typed","Verifying address","Sent · Checking the address",8],
  entering:[3,"typed","Opening YouTube","Sent · Checking the page",10],
  done:[4,"done","Task complete","YouTube is open",12]
};
const sceneNotes={
 ask:["Which tab?","Waiting for you",2],miss:["Wake word missed","No task started",1],
 timeout:["Screen capture stalled","No input sent",9],ready:["Ready for a task","No task running",0],
 ended:["Session ended","Screen and microphone off",0],listening:["Listening…","Simulated microphone",0],
 preview:["Preview ready","No input sent",2],
 stopped:["Task stopped","Queue cleared",8],paused:["Paused","No further input",8]
};
const goal="Open Chrome and go to YouTube";
const chat=setupConversation();
let demoFrozen=false,device="MacBook microphone",state="checking",lastRun="checking",pausedAt=8,pausedView="typed",events=[],filter="All",tick=null,toastTimer,source="Voice",display="Main display",mode="Live control",mic="Hands-free",compact=false,hidden=false,view="work",elapsed=8;
const esc=s=>String(s).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const fmt=t=>String(Math.floor(t/60)).padStart(2,"0")+":"+String(t%60).padStart(2,"0");
const btn=(action,label,glyph,cl="outline")=>'<button class="'+cl+'" data-action="'+action+'">'+(glyph?icon(glyph):"")+label+'</button>';
const tag=(k,t)=>'<span class="label">'+icon(k)+esc(t)+'</span>';
const insight=(type,k,title,body,extra="")=>'<div class="insight '+type+'"><div class="row">'+icon(k)+title+'</div>'+body+extra+'</div>';
const tinfo=()=>run[state]||[0,"start",...sceneNotes[state]];
function log(kind,message,t=elapsed){
 events.unshift(["10:42:"+String(t).padStart(2,"0"),kind,message]);
 events.length=Math.min(events.length,80);
}
function seed(which){
 events=[];filter="All";
 log("Screen","Main display selected. Video stream ready.",0);
 if(which==="miss"){log("Voice","Speech detected.",0);log("Voice","Wake word missing. No command was submitted.",1);return;}
 if(which==="ready"||which==="ended")return;
 log(source,which==="ask"?"Open YouTube":goal,0);
 if(which==="timeout"){
   log("Screen","Waiting for two fresh frames.",1);
   log("Screen","Timed out after 9 seconds. No new frames received.",9);return;
 }
 if(which==="ask"){log("Agent","Asked which tab to use. Queue held.",2);return;}
 const end=run[which]?.[4]||0;
 for(const [t,k,s] of [[1,"Agent",labels[0]+"."],[2,"Action",verified[0]+"."],[3,"Agent","Verified the Chrome window."],[4,"Action","Sent Command + L."],[5,"Agent","Verified that the address bar has focus."],[6,"Agent","Checked the keyboard target in Chrome."],[7,"Action","Sent text to the address bar."],[8,"Agent","Checking the visible address against youtube.com."],[9,"Agent","Verified youtube.com in the address bar."],[10,"Action","Sent Return."],[12,"Agent","Verified that YouTube is visible. Task completed."]]){
  if(t<=end)log(k,s,t);
 }
}
function taskSteps(idx,held){
 const count=idx===4?"4 of 4 verified":idx+" of 4 verified";
 const html=labels.map((label,n)=>{
  const ok=n<idx,focus=n===idx;
  const kind=ok?"ok":focus?(held?"warn":"now"):"next";
  const circle=ok?icon("check"):focus?held?icon("pause"):'<span class="spinner"></span>':n+1;
  const desc=ok?verified[n]:held?(focus?(["checking","entering"].includes(lastRun)?"Sent · Verification paused":"On hold"):"Pending"):focus?run[state][3]:"Queued";
  return '<li class="step '+kind+'"><span class="node">'+circle+'</span><div><div class="step-title">'+label+(keys[n]?'<kbd>'+keys[n]+'</kbd>':"")+'</div><small>'+desc+'</small></div></li>';
 }).join("");
 return '<div class="steps-block"><div class="step-head"><strong>Action queue</strong><span>'+count+'</span></div><ol class="steps">'+html+'</ol></div>';
}
function renderTask(){
 const [idx,,headline]=tinfo(),held=state==="paused",running=!!run[state]&&state!=="done";
 let title=goal, label=source+" command",glyph=source==="Voice"?"mic":"keyboard";
 let body="",actions="";
 const stop=btn("stop","Stop task","square","stop");
 const pause=btn("pause",held?"Resume":"Pause",held?"play":"pause");
 if(run[state]||held){
  body=taskSteps(held?run[lastRun][0]:idx,held);
  if(running){
   actions=pause+stop;
   if(state==="checking")body+=insight("","eye","Verifying the address","NanoMage will press Return once it sees youtube.com in Chrome’s address bar.");
   else body+=insight("","pulse",headline,["Checking the display before clicking the Chrome icon.","Confirming Chrome has keyboard focus.","Sending text to the focused address bar.","","Looking for the YouTube page in the latest frames."][phases.indexOf(state)]);
  }else if(held){
   body+=insight("warn","pause","Paused","Resume checks the screen again before acting. Inputs already sent stay in place.");
   actions=pause+stop;
  }else{
   body+=insight("ok","check","Task complete","YouTube is open in Chrome. No actions remain.");
   actions=btn("details","View activity","history")+btn("new","New task","up","primary");
  }
 }else if(state==="ask"){
   title="Open YouTube";label="Voice command";
   body=insight("warn","question","Where should I open YouTube?","Your current tab contains a document. Choose where to continue.",'<div>'+btn("chrome","New tab","")+btn("current","Current tab","")+'</div>')+
     '<p class="explain">Waiting for your answer. The task stays on hold until you reply or cancel.</p>';
   actions=btn("answer","Type an answer","keyboard")+stop;
 }else if(state==="timeout"){
   body=insight("warn","monitor","Screen capture timed out","No fresh frames arrived for 9 seconds. NanoMage stopped before sending any input.")+
    '<div class="health">'+stat("Display","No new frames",true)+stat("Model","Not called")+stat("Desktop input","None sent")+'</div>';
   actions=btn("stop","Cancel","x")+btn("retry","Retry capture","retry","primary");
 }else if(state==="miss"){
   title="No command started";label="Microphone";
   body=insight("warn","mic","Wake word missing","I heard “open Chrome and go to YouTube.” Start with “Computer” or use the mic button.")+
    '<p class="explain">Nothing was sent to the desktop. You can check the transcript before submitting it.</p>';
   actions=btn("mic","Speak again","mic")+btn("edit","Edit transcript","keyboard","primary");
 }else if(state==="stopped"){
   body=insight("","square","Task stopped","The remaining queue was cleared. Previously sent mouse and keyboard input may have taken effect.");
   actions=btn("details","View activity","history")+btn("new","New task","up","primary");
 }else if(state==="ended"){
   title="Session ended";label="Disconnected";glyph="power";
   body=insight("","monitor","Capture is off","The target and microphone have been released. Start a new simulated session to continue.");
   actions=btn("settings","Start session","power","primary");
 }else if(state==="listening"){
   title="Listening…";label="Voice input";
   body=insight("","mic","Simulated microphone","The sample command will appear here. No microphone permission is used.");
   actions=stop;
 }else if(state==="preview"){
   body=insight("","eye","Preview only","NanoMage proposes clicking Chrome in the Dock. No desktop input was sent.");
   actions=btn("new","New task","up")+btn("settings","Change mode","settings","primary");
 }else{
   title="Ready for a task";label="Connected";glyph="monitor";
   body=insight("","info","Try a sample command","Type “Open Chrome and go to YouTube” or try the simulated mic.");
   actions=btn("sample","Run sample task","play","primary");
 }
 $("taskBody").innerHTML='<div>'+tag(glyph,label)+'<h2 class="goal-title">'+esc(title)+'</h2></div>'+body+
   '<button class="detail-link" data-action="inspect">'+icon("pulse")+'Session diagnostics'+icon("right")+'</button>';
 $("taskActions").innerHTML=actions;
}
function stat(label,value,warn=false){return '<div class="stat"><span>'+esc(label)+'</span><strong'+(warn?' class="weak"':'')+'>'+esc(value)+'</strong></div>';}
function render(){
 const [idx,screen,headline,sub,seconds]=tinfo();
 const isHold=state==="paused"||state==="stopped";
 elapsed=isHold?pausedAt:seconds;
 const waiting=state==="ask",ended=state==="ended",timeout=state==="timeout";
 const running=!!run[state]&&state!=="done";
 $("historyStop").hidden=!(running||waiting||state==="paused"||state==="listening");
 $("timer").textContent=fmt(elapsed);
 $("app").classList.toggle("full",compact);
 $("work").hidden=view!=="work";$("activity").hidden=view==="work";
 $("home").setAttribute("aria-pressed",view==="work");$("history").setAttribute("aria-pressed",view!=="work");
 $("displayName").textContent=display;
 $("mode").classList.toggle("inactive",mode==="Preview"||ended);
 $("mode").innerHTML='<b class="dot"></b>'+(ended?"Disconnected":mode);
 $("fresh").classList.toggle("weak",timeout);
 $("fresh").innerHTML=icon("pulse")+(ended?"Capture off":timeout?"Stalled · 9s":"Updated 0.2s ago");
 $("fresh").title="View frame age and session diagnostics";
 $("fresh").setAttribute("aria-label", (timeout?"Screen stalled":"Screen status")+", view diagnostics");
 $("hide").innerHTML=icon(hidden?"blind":"eye");$("hide").title=hidden?"Show display preview":"Hide display preview";
 $("hide").setAttribute("aria-label",$("hide").title);
 $("input").placeholder=waiting?"Answer NanoMage…":ended?"Session ended":"Ask a question or give a command…";
 $("mini").querySelector('[data-action="quick"]').disabled=ended;
 $("input").disabled=ended;chat.resize();
 $("voiceButton").disabled=ended||mic==="Off";
 $("micLabel").textContent=ended||mic==="Off"?"Mic off":mic==="Hands-free"?"Listening for “Computer”":"Hold to talk";
 document.querySelector(".wave").hidden=mic==="Off"||ended;
 screenStep(state==="ask"?"document":isHold?pausedView:screen,!ended&&(running||state==="done"));
 $("veil").hidden=!(hidden||ended||timeout);
 $("veil").innerHTML=ended?icon("power")+"<b>Session ended</b>":timeout?icon("monitor")+"<b>Screen capture stalled</b><p>Last frame received 9 seconds ago</p>"+btn("retry","Retry capture","retry"):icon("blind")+"<b>Display preview hidden</b><p>The agent can still see the selected display.</p>"+btn("reveal","Show preview","eye");
 $("mini").hidden=!compact;
 $("miniInfo").innerHTML="<small>"+(ended?"Disconnected":mode+" · "+display)+"</small><b>"+esc(headline)+"</b>";
 $("miniPause").hidden=!running&&state!=="paused";
 $("miniPause").innerHTML=icon(state==="paused"?"play":"pause");
 $("miniPause").setAttribute("aria-label",state==="paused"?"Resume":"Pause");
 $("miniStop").hidden=!(running||state==="paused"||waiting||state==="listening");
 $("mini").querySelector('[data-action="mic"]').disabled=ended||mic==="Off";
 $("cases").innerHTML=Object.entries(cases).map(([key,label])=>'<button data-case="'+key+'" aria-pressed="'+(state===key||(key==="checking"&&running))+'">'+label+'</button>').join("");
 $("play").innerHTML=icon(tick?"pause":"play")+(tick?"Freeze demo":demoFrozen?"Continue demo":"Play demo");
 renderTask();if(view==="activity")renderHistory();
}
function renderHistory(){
 $("filters").innerHTML=["All","Voice","Agent","Action","Screen"].map(f=>'<button data-filter="'+f+'" aria-pressed="'+(f===filter)+'">'+f+'</button>').join("");
 const items=events.filter(e=>filter==="All"||e[1]===filter);
 $("events").innerHTML=items.length?items.map(row=>'<tr>'+row.map(cell=>'<td>'+esc(cell)+'</td>').join("")+'</tr>').join(""):'<tr><td colspan="3">No events in this category.</td></tr>';
}
function clear(){clearTimeout(tick);tick=null;demoFrozen=false;$("notice").hidden=true;}
function tabChoice(choice=""){
 labels[0]=choice==="new"?"Open a new tab":choice==="current"?"Use current tab":"Open Chrome";
 verified[0]=choice==="new"?"New tab is open":choice==="current"?"Chrome is active":"Chrome is open";
 keys[0]=choice==="new"?"⌘ T":"";
}
function choose(which){
 tabChoice();$("notice").hidden=true;
 clear();hidden=false;state=which;source="Voice";mode="Live control";mic="Hands-free";display="Main display";view="work";$("input").value="";
 if(which==="ask"||which==="miss")compact=false;
 seed(state);render();chat.reset(state);
}
function advance(){
 clear();
 const i=phases.indexOf(state);
 if(i<0||i===phases.length-1){render();return;}
 tick=setTimeout(()=>{
   state=phases[i+1];seed(state);advance();
   if(state==="checking"||state==="done")chat.update(state);
 },1900);
 render();
}
function sample(by="Voice",message=goal){
 clear();source=by;state=mode==="Preview"?"preview":"opening";hidden=false;view="work";seed(state);
 if(state==="preview")log("Agent","Preview generated. No input sent.",2);
 if(message)chat.user(message,by);
 chat.update(state);
 advance();
}
function pause(){
 if(state==="paused"){state=lastRun;chat.reply("Resuming after a fresh screen check.");advance();return;}
 if(!run[state]||state==="done")return;
 clear();lastRun=state;pausedAt=elapsed;pausedView=run[state][1];state="paused";chat.update(state);log("Agent","Paused. The pending plan is held.");render();
}
function stop(){
 clear();pausedAt=elapsed;
 if(state!=="paused"&&state!=="stopped")pausedView=tinfo()[1];
 state="stopped";chat.update(state);log("Agent","Task stopped. Pending actions cleared.");render();
}
function toast(text){
 clearTimeout(toastTimer);$("notice").textContent=text;$("notice").hidden=false;
 toastTimer=setTimeout(()=>{$("notice").hidden=true;},3400);
}
function dialog(title,html){
 $("modalTitle").textContent=title;$("content").innerHTML=html;
 if(!$("modal").open)$("modal").showModal();
}
function select(label,id,values,picked){
 return '<label>'+label+'<select id="'+id+'">'+values.map(v=>'<option'+(v===picked?" selected":"")+'>'+v+'</option>').join("")+'</select></label>';
}
function settings(){
 const ended=state==="ended";
 dialog("Session settings",'<p>Simulated controls only. No screen, microphone or keyboard access.</p>'+
 select("Target","targetChoice",["Main display","Display 2"],display)+
 select("Control mode","modeChoice",["Live control","Preview"],mode)+
 select("Voice input","micChoice",["Hands-free","Hold to talk","Off"],mic)+
 select("Microphone","deviceChoice",["MacBook microphone","USB headset"],device)+
 '<p>Changing sessions clears pending actions. Preview shows proposals without sending input.</p><div class="row">'+(ended?"":btn("end","End session","power","stop"))+btn("save",ended?"Start session":"Apply settings",null,"primary")+'</div>');
}
function inspect(){
 const bad=state==="timeout",off=state==="ended";
 dialog("Session diagnostics",'<p>Illustrative values for this prototype.</p>'+
 stat("Target",display)+stat("Capture",off?"Off":bad?"Stalled":"Current",bad)+
 stat("Last frame",off?"—":bad?"9.2 seconds ago":"0.2 seconds ago",bad)+
 stat("Capture rate",off||bad?"0 fps":"3.9 fps")+
 stat("Frames this session",off?"—":"36 total")+
 stat("Model",bad?"Not called":"Mage-VL · Local")+
 stat("Microphone",off||mic==="Off"?"Off":device)+stat("Voice activation",off?"Off":mic)+
 '<p>The frame count grows while capture is active. The agent uses short clips when it needs to act or check a result.</p>'+btn("details","Open activity","history","primary"));
}
function answerTab(newTab,answer){
 tabChoice(newTab?"new":"current");
 chat.user(answer);
 sample("Typed",null);
}
function act(a){
 if(a==="save"){
  device=$("deviceChoice").value;mode=$("modeChoice").value;mic=$("micChoice").value;display=$("targetChoice").value;
 }
 if($("modal").open)$("modal").close();
 switch(a){
 case "compact":case "expand":compact=!compact;render();if(!compact)chat.latest();break;
 case "settings":settings();break;
 case "inspect":inspect();break;
 case "shortcuts":dialog("Emergency stop","<p>In the proposed app, Escape stops the task and clears unsent actions. Ending the session also turns off capture and the microphone.</p><p>This prototype affects the simulated session only.</p>"+btn("end","End session","power","primary"));break;
 case "details":compact=false;view="activity";filter="All";render();break;
 case "pause":pause();break;
 case "stop":stop();break;
 case "retry":chat.user("Retry capture");sample(source,null);toast("Fresh frames received. Starting a new attempt.");break;
 case "sample":tabChoice();sample("Typed");break;
 case "chrome":case "current":
  answerTab(a==="chrome",a==="chrome"?"New tab":"Current tab");break;
 case "quick":chat.showCompact();break;
 case "edit":case "answer":case "new":
  if(a!=="answer"){clear();state="ready";render();}
  $("input").value=a==="edit"?goal:"";chat.focus();break;
 case "end":case "save":
  clear();state=a==="end"?"ended":"ready";$("input").value="";hidden=false;seed(state);render();chat.update(state);break;
 case "reveal":hidden=false;render();break;
 case "mic":
  clear();state="listening";source="Voice";log("Voice","Voice input started.");
  tick=setTimeout(()=>sample("Voice"),1600);render();toast("Simulating “Computer, open Chrome and go to YouTube.”");break;
 }
}
$("home").onclick=()=>{view="work";render();};
$("history").onclick=()=>act("details");
$("expand").onclick=()=>act("compact");
$("hide").onclick=()=>{hidden=!hidden;render();};
$("close").onclick=()=>$("modal").close();
$("modal").addEventListener("click",e=>{if(e.target===$("modal"))$("modal").close();});
$("play").onclick=()=>{
 if(tick){clear();if(state==="listening")state="ready";else demoFrozen=true;render();return;}
 if(demoFrozen){advance();return;}
 if(state==="ended")choose("ready");
 view="work";
 tabChoice();sample();
};
document.addEventListener("click",e=>{
 const b=e.target.closest("button");if(!b||b.disabled)return;
 if(b.dataset.case)choose(b.dataset.case);
 if(b.dataset.action)act(b.dataset.action);
 if(b.dataset.filter){filter=b.dataset.filter;renderHistory();}
});
document.addEventListener("keydown",e=>{
 if(e.key==="/"&&!$("modal").open&&!$("quickChat").open&&!e.target.matches("input,textarea,select")){
   e.preventDefault();
   if(compact)act("quick");
   else{view="work";render();chat.focus();}
 }
 if(e.key==="Escape"){
   if((run[state]&&state!=="done")||["ask","paused","listening"].includes(state)){
     e.preventDefault();
     if($("modal").open)$("modal").close();
     if($("quickChat").open)$("quickChat").close();
     stop();
   }else if(compact&&!$("modal").open&&!$("quickChat").open){compact=false;render();}
 }
});
$("command").onsubmit=e=>{
 e.preventDefault();
 const raw=$("input").value.trim();
 if(!raw||state==="ended")return;
 $("input").value="";
 chat.focus();
 if(state==="ask"&&/^(current|this)( tab)?[.!]?$/i.test(raw)){answerTab(false,raw);return;}
 if(state==="ask"&&/^(a )?new( tab)?[.!]?$/i.test(raw)){answerTab(true,raw);return;}
 if(raw.replace(/\s+/g," ").replace(/[.!]$/,"").toLowerCase()===goal.toLowerCase()){
   tabChoice();sample("Typed",raw);return;
 }
 chat.user(raw);
 if(/^(cancel|stop)( task)?[.!]?$/i.test(raw)){
   if((run[state]&&state!=="done")||["ask","listening","paused"].includes(state))stop();
   else chat.reply("There’s no running task to stop.");
 }else if(/^pause[.!]?$/i.test(raw)&&run[state]&&state!=="done")pause();
 else if(/^resume[.!]?$/i.test(raw)&&state==="paused")pause();
 else if(state==="ask")chat.reply("Your document is open. Reply “new tab” to keep it open or “current tab” to replace it.");
 else chat.answer(raw);
};
choose("checking");
