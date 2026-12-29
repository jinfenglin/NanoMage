import {icon} from "./icons.js";
import {actionText} from "/agent.js";

export const escapeText=s=>String(s??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
export const button=(action,label,glyph,style="outline")=>
  '<button class="'+style+'" data-action="'+action+'">'+(glyph?icon(glyph):"")+escapeText(label)+'</button>';
export function duration(seconds){
  return [Math.floor(seconds/60),Math.floor(seconds%60)].map(n=>String(n).padStart(2,"0")).join(":");
}
const phases={
 idle:"Ready for a command",running:"Working",paused:"Paused",wait:"Waiting for your reply",
 preview:"Preview only",answer:"Answered",stopped:"Stopped",done:"Task complete",cancelled:"Cancelled"
};

// Only delivery and visual receipts can advance a step. The provisional tail
// is replaced on each proposal and never treated as evidence of execution.
export class Task {
  constructor(){
    this.state="idle";
    this.title="";
    this.steps=[];
    this.note="";
    this.phase="";
    this.retry=false;
    this.retryStep=null;
    this.started=null;
    this.finished=null;
  }
  get busy(){return ["running","paused","wait"].includes(this.state);}
  get heading(){return this.state==="running"?this.phase||"Working":phases[this.state];}
  get seconds(){return this.started===null?0:((this.finished??performance.now())-this.started)/1000;}
  get current(){return this.steps.find(s=>s.status==="now");}
  discard(){
    this.steps=this.steps.filter(s=>s.status!=="next");
    const last=this.current;
    if(last){
      last.status=last.textVerified?"ok":"warn";
      last.note=last.textVerified?"Text verified by macOS":last.sent?"Sent · Unverified":"Delivery unconfirmed";
    }
  }
  update(e){
    switch(e.kind){
    case "command":
      if(this.state!=="wait"||e.replace){
        Object.assign(this,new Task());
        this.source=e.source;
        this.title=e.goal||e.text;
        this.started=performance.now();
      }
      if(e.correction){
        this.discard();
        this.title=e.correction;
        this.source=e.source;
        this.revised=true;
      }
      this.state="running";this.phase="Reading screen";this.note="";this.retry=false;this.retryStep=null;
      break;
    case "phase":
      if(e.replan){
        this.discard();
        this.note="Checking the current screen for a different next action.";
      }
      this.phase=e.text;
      this.handoff=e.handoff||null;
      break;
    case "proposal":
      this.note="";
      this.steps.length=Math.min(this.steps.length,e.step-1);
      this.steps.push({action:e.action,status:"now",note:"Proposed"});
      for(const a of e.upcoming||[])this.steps.push({action:a,status:"next",note:"Queued"});
      this.phase="Checking input";this.note="";
      break;
    case "receipt":{
      const step=this.current;
      if(!step)break;
      if(e.status==="dispatched"){
        step.sent=true;step.textVerified=e.text_verified===true;
        step.note=step.textVerified?"Text verified by macOS":"Sent · Checking result";
        this.phase=step.textVerified?"Checking next step":"Verifying input";
      }else if(e.status==="preview"){
        step.status="preview";step.note="Proposed · No input sent";
        this.steps.filter(s=>s.status==="next").forEach(s=>s.note="Planned");
      }else{
        step.status="warn";step.note=[e.status,e.reason].filter(Boolean).join(" · ").replaceAll("_"," ");
      }
      break;
    }
    case "check":{
      const step=this.current||this.steps.filter(s=>s.status!=="next").at(-1);
      if(!step)break;
      const ok=["progress","done"].includes(e.status);
      const pending=["pending","uncertain"].includes(e.status);
      step.status=ok||step.textVerified?"ok":pending?"now":"warn";
      step.note=step.textVerified?"Text verified by macOS":ok?"Verified":pending?"Sent · Rechecking":"Could not verify";
      step.evidence=e.text;this.note=e.text;
      if(e.update==="replace"||(!pending&&e.update!=="keep"))this.steps=this.steps.filter(s=>s.status!=="next");
      break;
    }
    case "paused":
      this.state="paused";this.note=e.text;
      this.steps=this.steps.filter(s=>s.status!=="next");
      if(this.current)this.current.note=this.current.sent?"Sent · Verification paused":"Delivery unconfirmed";
      break;
    case "resumed":
      this.state="running";this.phase="Rechecking the screen";this.note="";
      break;
    case "reply":case "wait":case "cancelled":
      this.state=e.kind==="wait"?"wait":e.kind==="cancelled"?"cancelled":e.outcome||"stopped";
      if(this.state!=="preview")this.discard();
      if(!this.busy)this.finished=performance.now();
      this.retry=Boolean(e.retry);
      this.retryStep=e.retryStep??null;
      this.retryRevision=e.retryRevision;
      this.note=e.text;this.handoff=null;
      break;
    }
  }
}

function queueHtml(task){
  if(!task.steps.length)return "";
  const count=task.steps.filter(s=>s.status==="ok").length;
  const summary=task.state==="preview"?task.steps.length+" planned":
    task.state==="done"&&count<task.steps.length?task.steps.length+" attempts · "+count+" verified":
    count+" of "+task.steps.length+" verified";
  const steps=task.steps.map((s,i)=>{
    const badge=s.status==="ok"?icon("check"):s.status==="warn"?"!":
      s.status==="now"?task.state==="paused"?icon("pause"):'<span class="spinner"></span>':i+1;
    const a=s.action;
    const label=a.op==="hotkey"?"Keyboard shortcut":a.op==="key"?"Press key":actionText(a);
    const key=a.keys?.join(" + ")||a.key;
    const detail=s.evidence?'<details><summary>'+escapeText(s.note)+'</summary><p>'+escapeText(s.evidence)+'</p></details>':escapeText(s.note);
    return '<li class="step '+s.status+'"><span class="node">'+(task.retryStep===i+1?i+1:badge)+'</span><div><div class="step-title"><span>'+escapeText(label)+'</span>'+
      (key?'<kbd>'+escapeText(key.toUpperCase())+'</kbd>':"")+'</div><small>'+detail+'</small></div></li>';
  }).join("");
  return '<div class="steps-block"><div class="step-head"><strong>Action queue</strong><span>'+
    summary+'</span></div><ol class="steps">'+steps+'</ol></div>';
}

function note(kind,glyph,heading,text){
  return '<div class="insight '+kind+'"><div class="row">'+icon(glyph)+escapeText(heading)+'</div>'+escapeText(text)+'</div>';
}
export function renderTask(task,session,ended){
  const body=document.getElementById("taskBody");
  const controls=document.getElementById("taskActions");
  const details=button("inspect","Session diagnostics","pulse","detail-link");
  const stop=button("stop","Stop task","square","stop");
  let html="",actions="";
  if(!session){
    html='<div class="intro-text"><h2 class="goal-title">'+(ended?"Session ended":"Set up your workspace")+'</h2><p>Ask Mage-VL a question here, or start a session to work with your screen.</p></div>'+
      '<div class="guide">'+[
        ["eye","Preview first","See proposed actions without sending input."],
        ["cursor","Live control","Let NanoMage use the mouse and keyboard on a selected Mac display."],
        ["mic","Voice commands","Choose hands-free or hold to talk. The microphone starts off."]
      ].map(([symbol,title,copy])=>'<div>'+icon(symbol)+'<div><strong>'+title+'</strong><p>'+copy+'</p></div></div>').join("")+'</div>';
    if(ended)html+=note("","power","Disconnected",ended);
    actions=button("setup","Start session","play","primary");
  }else if(!task.title){
    html='<div><span class="label">'+icon("monitor")+escapeText(session.target)+'</span><h2 class="goal-title">Ready for a task</h2></div>'+
      note("","info",session.live?"Live control":"Preview",session.live?"Focus the target window when prompted. Escape ends the session.":"The agent can read the shared screen and propose steps. No input will be sent.")+
      '<div class="examples"><strong>Try a message</strong>'+button("exampleAsk","What’s on my screen?","chat")+button("exampleTask","Open Chrome and go to YouTube","keyboard")+'</div>';
    actions=button("end","End session","power");
  }else{
    const running=task.state==="running",paused=task.state==="paused";
    const tone=task.state==="done"?"ok":["wait","stopped","paused"].includes(task.state)?"warn":"";
    const glyph=task.state==="done"?"check":task.state==="wait"?"question":paused?"pause":running?"pulse":"info";
    const hint=task.handoff&&running
      ? (task.handoff==="restore"?"Checking the last verified window before continuing.":"Choose the window you want to control. NanoMage will continue when it has focus.")
      : task.note||
      (task.current?.sent?"Waiting for visible evidence before sending another input.":"The next step depends on the latest screen video.");
    html='<div><span class="label">'+(task.source==="voice"?icon("mic")+"Voice command":icon("keyboard")+"Typed message")+(task.revised?" · Latest correction":"")+'</span><h2 class="goal-title">'+escapeText(task.title)+'</h2></div>'+
      queueHtml(task)+note(tone,glyph,task.heading,hint);
    if(running||paused)actions=button(paused?"resume":"pause",paused?"Resume":"Pause",paused?"play":"pause")+stop;
    else if(task.state==="wait")actions=(task.retryStep?
      button("retryStep","Retry step "+task.retryStep,"retry","primary"):
      button("respond","Reply","chat"))+stop;
    else actions=button("details","View activity","history")+
      (task.retry?button("retry","Retry","retry","primary"):button("new","New task","up","primary"));
  }
  const wasOpen=Array.from(body.querySelectorAll(".step details")).map(d=>d.open);
  const previous=body.scrollTop;
  body.innerHTML=html+details;
  body.querySelectorAll(".step details").forEach((d,i)=>{d.open=!!wasOpen[i];});
  body.scrollTop=previous;
  controls.innerHTML=actions;
}
