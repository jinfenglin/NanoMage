import {voiceControls} from "/voice.js";
// One session, two views. The floating panel never opens another stream or socket.
const $=id=>document.getElementById(id);
const now=()=>performance.now()/1000;

export function monitor(s,{control,audio,cancel,disconnect,error}){
  let panel=null, closed=false, frames=0, lastVideo=0;
  let phaseAt=now(),busy=false;
  let showing=false;
  const started=phaseAt;
  const mic=s.capture.mic?.getAudioTracks()[0];
  const surface=s.live?"Live · Display "+s.screen:"Preview";

  function each(id,fn){
    fn($(id));
    if(panel&&!panel.closed){
      const el=panel.document.getElementById(id);
      if(el)fn(el);
    }
  }
  const text=(id,value)=>each(id,el=>{if(el.textContent!==value)el.textContent=value;});
  const hide=(id,value)=>each(id,el=>{el.hidden=value;});
  function log(message){
    const time=new Date().toLocaleTimeString([], {hour12:false});
    text("latest",message);
    each("events",list=>{
      const row=list.ownerDocument.createElement("li");
      const stamp=list.ownerDocument.createElement("time");
      stamp.textContent=time;
      row.append(stamp,message);
      list.prepend(row);
      while(list.children.length>48)list.lastChild.remove();
    });
  }
  function speech(message){
    hide("speech",!message);
    text("speech",message);
  }
  const voice=voiceControls(s,{control,audio,cancel,error,each,speech});
  const {resetHold,pcm,abortHold}=voice;
  function plan(steps=[]){
    text("queuedSteps",steps.join("\n"));
    hide("queuedSteps",!steps.length);
  }
  function retry(event){
    hide("retryStep",!event?.retryStep);
    if(event?.retryStep)each("retryStep",button=>{
      button.textContent="Retry step "+event.retryStep;
      button.dataset.revision=event.retryRevision;
    });
  }
  function phase(message,running=true){
    phaseAt=now();
    busy=running;
    text("elapsed","");
    text("agentStatus",message);
    hide("cancelGoal",!running);
  }
  function update(){
    const t=now();
    if(busy)text("elapsed",Math.floor(t-phaseAt)+"s");
    const stale=t-(lastVideo||started)>4;
    const stalled=s.live?"Capture stalled · Check display":"Video stalled · Check sharing";
    text("frameCount",stale?stalled:frames?frames+" frames":"Starting video…");
    voice.update();
  }
  function bind(doc){
    const get=id=>doc.getElementById(id);
    get("showDisplay").onclick=()=>{
      if(!s.live||closed)return;
      showing=!showing;
      control({op:"monitor",visible:showing});
      text("showDisplay",showing?"Hide display":"Show display");
      each("showDisplay",el=>el.setAttribute("aria-expanded",String(showing)));
      if(!showing)clearImage();
    };
    get("cancelGoal").onclick=()=>{resetHold();cancel();};
    get("retryStep").onclick=e=>{
      resetHold();
      control({op:"retry_step",revision:Number(e.currentTarget.dataset.revision)});
    };
    get("disconnect").onclick=disconnect;
    voice.bind(doc);
  }
  function clearImage(){
    each("displayImage",el=>{el.hidden=true;el.removeAttribute("src");});
  }

  async function float(){
    if(panel&&!panel.closed){panel.close();return;}
    let win;
    try{
      if(window.documentPictureInPicture){
        try{win=await window.documentPictureInPicture.requestWindow({width:410,height:360});}
        catch{/* A regular window can be moved to a second display. */}
      }
      win??=window.open("","_blank","popup,width=420,height=390");
      if(!win)throw Error("Allow pop-ups for this local site to open the monitor.");
      if(closed){win.close();return;}
      const doc=win.document;
      doc.title="NanoMage · Chat monitor";
      for(const sheet of document.querySelectorAll('link[rel="stylesheet"]')){
        const copy=sheet.cloneNode();copy.href=sheet.href;doc.head.append(copy);
      }
      doc.body.className="floating";
      doc.body.replaceChildren(doc.importNode($("agentBar"),true));
      doc.getElementById("floatMonitor").remove();
      doc.getElementById("activity").open=true;
      bind(doc);
      panel=win;
      $("floatMonitor").textContent="Close monitor";
      win.addEventListener("keydown",e=>{if(e.key==="Escape")disconnect();});
      win.addEventListener("pagehide",()=>{
        if(panel!==win)return;
        panel=null;
        $("floatMonitor").textContent="Float monitor";
        if(!closed)abortHold();
      },{once:true});
      update();
    }catch(e){win?.close();panel=null;error(e.message);}
  }

  $("events").replaceChildren();
  $("activity").open=false;
  $("floatMonitor").textContent="Float monitor";
  $("floatMonitor").onclick=float;
  $("agentBar").classList.toggle("live",s.live);
  $("agentBar").hidden=false;
  text("agentMode",surface);
  hide("showDisplay",!s.live);
  text("showDisplay","Show display");
  $("showDisplay").setAttribute("aria-expanded","false");
  hide("talk",!s.push);
  hide("level",!mic);
  hide("resumeMic",true);
  text("micStatus",mic?"Starting mic…":"Mic off · Typed commands only");
  speech(!mic?"":s.push?"Hold to talk and release to send. No wake word needed.":"Say “Computer” followed by your command.");
  phase("Ready for a command",false);
  bind(document);
  log(surface+" · "+(!mic?"Keyboard":s.push?"Hold to talk":"Listening for “Computer”"));
  update();
  const timer=setInterval(update,500);
  return {
    pcm,log,phase,speech,resetHold,plan,retry,
    frame(jpeg){
      frames++;lastVideo=now();
      if(showing&&jpeg)each("displayImage",el=>{el.src="data:image/jpeg;base64,"+jpeg;el.hidden=false;});
    },
    close(){
      closed=true;
      plan();
      retry();
      clearInterval(timer);
      clearImage();
      voice.close();
      panel?.close();
      panel=null;
      $("agentBar").hidden=true;
      $("events").replaceChildren();
      speech("");
      for(const id of ["floatMonitor","showDisplay","retryStep","cancelGoal","disconnect","resumeMic","talk"]){
        const button=$(id);
        button.replaceWith(button.cloneNode(true));
      }
    }
  };
}
