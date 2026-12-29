import {icon} from "./icons.js";

const $=id=>document.getElementById(id);

// The pop-out mirrors the active session. It has no agent connection of its own.
export function compact(act, report){
  let panel=null, open=false, binding=null, info=null, generation=0;
  function doc(){
    try{return panel&&!panel.closed?panel.document:null;}catch{return null;}
  }
  function close(){
    generation++;
    binding?.abortHold();
    if(doc())panel.close();
    panel=null;open=false;binding=null;
    $("float").textContent="Compact view";
    $("float").insertAdjacentHTML("afterbegin",icon("pip"));
  }
  function syncChat(){
    const d=doc();
    if(!d||!open)return;
    const field=d.getElementById("input"),intent=d.getElementById("intent");
    if(field.value!==$("input").value)field.value=$("input").value;
    field.placeholder=$("input").placeholder;
    field.style.height="auto";
    field.style.height=Math.min(84,field.scrollHeight)+"px";
    const send=d.getElementById("send");
    send.disabled=$("send").disabled;
    const main=$("intent");
    if(intent.innerHTML!==main.innerHTML)intent.innerHTML=main.innerHTML;
    intent.value=main.value;intent.disabled=main.disabled;
    const list=d.getElementById("messages");
    const nearBottom=list.scrollHeight-list.clientHeight-list.scrollTop<24;
    if(list.innerHTML!==$("messages").innerHTML){
      list.replaceChildren(...Array.from($("messages").children,el=>d.importNode(el,true)));
      if(nearBottom)list.scrollTop=list.scrollHeight;
    }
  }
  function update(data){
    info=data;
    const d=doc();
    if(!d)return;
    const get=id=>d.getElementById(id);
    get("compactTarget").textContent=data.target;
    get("compactStatus").textContent=data.phase;
    get("compactStatus").title=data.phase;
    get("compactPause").hidden=!data.running&&!data.paused;
    get("compactPause").innerHTML=icon(data.paused?"play":"pause");
    get("compactPause").title=data.paused?"Resume":"Pause";
    get("compactPause").setAttribute("aria-label",get("compactPause").title);
    get("compactStop").disabled=!data.canStop;
    get("talk").hidden=!data.push;
    get("voiceButton").hidden=true;
    get("compactSpeech").textContent=data.speech;
    get("compactSpeech").hidden=!data.speech;
    get("level").hidden=!data.voice;
  }
  async function toggle(voice){
    if(doc()){close();return;}
    const rev=++generation;
    let win;
    try{
      if(window.documentPictureInPicture){
        try{win=await window.documentPictureInPicture.requestWindow({width:475,height:136});}
        catch{/* Some browsers only allow a regular pop-up. */}
      }
      win??=window.open("","_blank","popup,width=475,height=300");
      if(!win)throw Error("Allow pop-ups for this local site to use Compact view.");
      if(rev!==generation){win.close();return;}
      const d=win.document;
      d.title="NanoMage · Desktop controller";
      const sheet=d.createElement("link");sheet.rel="stylesheet";sheet.href=location.origin+"/desktop/style.css";
      d.head.append(sheet);d.body.className="compact";
      d.body.innerHTML=`<section class="mini">
        <button class="icon" id="back" title="Return to workspace" aria-label="Return to workspace"><img src="${location.origin}/desktop/mark.svg" width="27" alt=""></button>
        <div class="summary"><small id="compactTarget"></small><strong id="compactStatus" role="status"></strong></div>
        <button class="icon" id="toggleChat" title="Conversation" aria-label="Conversation" aria-expanded="false">${icon("chat")}</button>
        <button class="icon" id="compactPause"></button>
        <button class="icon stop" id="compactStop" aria-label="Stop task" title="Stop task">${icon("square")}</button>
        <button class="icon" id="closePanel" title="Close compact view" aria-label="Close compact view">${icon("x")}</button>
      </section>
      <div class="mini-voice"><meter id="level" min="0" max="100" aria-label="Mic level"></meter><span id="compactSpeech"></span><button id="resumeMic" hidden>Resume mic</button><button id="talk" hidden>Hold to talk</button></div>
      <div id="compactChat" hidden><div id="messages" role="log"></div></div>`;
      const get=id=>d.getElementById(id);
      const form=d.importNode($("command"),true);
      form.querySelector("#talk").remove();
      get("compactChat").append(form);
      get("back").onclick=()=>{close();window.focus();};
      get("closePanel").onclick=close;
      get("compactPause").onclick=()=>act(info.paused?"resume":"pause");
      get("compactStop").onclick=()=>act("stop");
      get("toggleChat").onclick=()=>{
        open=!open;
        get("toggleChat").setAttribute("aria-expanded",String(open));
        get("compactChat").hidden=!open;
        try{win.resizeTo(Math.max(475,win.outerWidth),open?490:142);}catch{}
        if(open){syncChat();get("input").focus();get("messages").scrollTop=get("messages").scrollHeight;}
      };
      const copy=()=>{
        $("intent").value=get("intent").value;
        $("input").value=get("input").value;
        $("input").dispatchEvent(new Event("input"));
      };
      get("intent").onchange=()=>{copy();$("intent").dispatchEvent(new Event("change"));get("input").focus();};
      get("input").oninput=copy;
      get("input").onkeydown=e=>{
        if(e.key==="Enter"&&!e.shiftKey&&!e.isComposing&&e.keyCode!==229){
          e.preventDefault();if(!e.repeat)form.requestSubmit();
        }
      };
      form.onsubmit=e=>{e.preventDefault();copy();$("command").requestSubmit();syncChat();};
      win.addEventListener("keydown",e=>{if(e.key==="Escape")act("end");});
      win.addEventListener("pagehide",()=>{if(panel===win){panel=null;close();}},{once:true});
      panel=win;binding=voice;
      voice.bind(d);
      update(info);
      $("float").innerHTML=icon("pip")+"Close compact";
    }catch(e){
      win?.close();close();report(e.message);
    }
  }
  return {toggle,close,update,syncChat,doc};
}
