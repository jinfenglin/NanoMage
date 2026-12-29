// Microphone health and push-to-talk share one audio clock in both clients.
const now=()=>performance.now()/1000;
export function voiceControls(s,{control,audio,cancel,error,each,speech}){
  const started=now(),mic=s.capture.mic?.getAudioTracks()[0];
  const text=(id,value)=>each(id,el=>{if(el.textContent!==value)el.textContent=value;});
  const hide=(id,value)=>each(id,el=>{el.hidden=value;});
  let closed=false,hold=null,lastAudio=0,lastSound=0;
  function update(){
    const t=now();
    if(!mic)return;
    const suspended=s.capture.context.state!=="running";
    hide("resumeMic",!suspended);
    const state=suspended?"Audio paused":mic.muted?"Mic muted":
      t-(lastAudio||started)>2?"No audio packets":!lastAudio?"Starting mic…":
      !lastSound&&t-started>5?"No sound yet · Check mic":"Mic on";
    text("micStatus",state+" · "+(mic.label||"Default microphone"));
    if(suspended||t-lastAudio>1)each("level",el=>{el.value=0;});
  }
  function resetHold(){
    if(!hold)return;
    clearTimeout(hold.timeout);
    hold=null;
    text("talk","Hold to talk");
    each("talk",el=>el.classList.remove("recording"));
  }
  function abortHold(){
    if(!hold)return;
    resetHold();
    cancel();
  }
  function begin(){
    if(closed||hold)return;
    if(!lastAudio||now()-lastAudio>1||mic.muted){
      speech("No microphone signal yet. Check the meter and try again.");
      return;
    }
    hold={start:s.capture.elapsed(),end:null,timeout:setTimeout(()=>{
      abortHold();
      speech("Recording expired. Hold for less than eight seconds.");
    },8000)};
    control({op:"talk",pressed:true});
    text("talk","Release to send");
    each("talk",el=>el.classList.add("recording"));
  }
  function release(){
    if(!hold||hold.end!==null)return;
    hold.end=s.capture.elapsed();
    // Wait for the last worklet packet so a final syllable isn't lost.
    text("talk","Finishing…");
  }
  function pcm(stamp,samples){
    if(closed)return;
    lastAudio=now();
    let power=0;
    for(const v of samples)power+=v*v;
    const db=10*Math.log10(Math.max(1,power/samples.length)/(32768**2));
    if(db>-55)lastSound=lastAudio;
    each("level",el=>{el.value=Math.max(0,(db+65)*1.65);});
    if(!s.push){audio(stamp,samples);return;}
    if(!hold)return;
    const first=Math.max(0,Math.ceil((hold.start-stamp)*16000));
    const end=hold.end===null?samples.length:Math.min(samples.length,Math.floor((hold.end-stamp)*16000));
    if(end>first)audio(stamp+first/16000,samples.slice(first,end));
    if(hold.end!==null&&stamp+samples.length/16000>=hold.end){
      resetHold();
      control({op:"talk",pressed:false});
    }
  }
  function bind(doc){
    const get=id=>doc.getElementById(id);
    get("resumeMic").onclick=()=>s.capture.context.resume().then(update).catch(e=>error(e.message));
    const b=get("talk");
    b.onpointerdown=e=>{
      if(e.button!==0||!e.isPrimary)return;
      b.setPointerCapture(e.pointerId);
      begin();
    };
    b.onpointerup=release;
    b.onpointercancel=abortHold;
    b.onlostpointercapture=()=>{if(hold?.end===null)abortHold();};
    b.onkeydown=e=>{
      if(e.key===" "||e.key==="Enter"){e.preventDefault();if(!e.repeat)begin();}
    };
    b.onkeyup=e=>{if(e.key===" "||e.key==="Enter"){e.preventDefault();release();}};
    b.onblur=()=>{if(hold?.end===null)abortHold();};
  }
  return {bind,pcm,update,resetHold,abortHold,close(){closed=true;resetHold();}};
}
