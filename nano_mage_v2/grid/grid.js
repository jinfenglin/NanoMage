import {Capture, IDLE_FPS} from "/capture.js";
import {canvasPoint, colors, csv, layout, metrics, palette, score, spokenColor, targets} from "/score.js";

const $ = id=>document.getElementById(id);
const canvas = $("board"), ctx = canvas.getContext("2d",{alpha:false});
const number = id=>$(id).valueAsNumber;
const mode = ()=>$("settings").elements.mode.value;
const title = s=>s[0].toUpperCase()+s.slice(1);
const duration = ms=>ms==null ? "—" : ms<1000 ? Math.round(ms)+" ms" : (ms/1000).toFixed(2)+" s";
let run=null, records=[], board;
const originalTitle=document.title;

function paint(point=null,hit=false) {
  const {cell,rows,cols,width,height,cells} = board;
  if (canvas.width!==width || canvas.height!==height) {
    canvas.width=width;
    canvas.height=height;
  }
  ctx.fillStyle="white";
  ctx.fillRect(0,0,width,height);
  const gap=Math.max(1,Math.round(cell*.035));
  for(let r=1;r<=rows;r++) for(let c=1;c<=cols;c++) {
    const color=colors.find(k=>cells[k].row===r && cells[k].column===c);
    ctx.fillStyle=palette[color] || "#e9edf5";
    ctx.beginPath();
    ctx.roundRect((c-1)*cell+gap,(r-1)*cell+gap,cell-gap*2,cell-gap*2,Math.min(9,cell*.1));
    ctx.fill();
  }
  if(point) {
    // Show the actual hit location only after scoring the unmarked frame.
    for(const [width,color] of [[9,"white"],[5,hit?"#00735c":"#231b43"]]){
      ctx.beginPath();
      ctx.arc(...point,Math.max(7,Math.min(cell*.22,19)),0,Math.PI*2);
      ctx.lineWidth=width;
      ctx.strokeStyle=color;
      ctx.stroke();
    }
  }
}

function preview(){
  if(run)return;
  const voice=mode()==="voice", auto=mode()==="auto", real=$("mouse").checked;
  $("freeChoice").hidden=auto;
  $("free").disabled=auto;
  $("start").textContent=auto ? (real?"Start auto run with real mouse":"Start auto run")
    : real?"Start real mouse test":voice?"Start voice test":"Start typed test";
  $("privacy").textContent=real?"Keep the full grid visible in Chrome or, on Windows, Edge. Press Esc to stop.":voice?"Microphone only · Audio stays local and isn’t saved.":"No microphone access needed.";
  $("intro").textContent=auto
    ? "Each round sends Mage-VL a color command. The agent finds the cell on the grid."
    : $("free").checked
      ? "Name one color per command. Accuracy uses the color in the recognized command."
      : "Give Mage-VL one command per round. Only the grid is visible to the agent.";
  if(!$("settings").checkValidity())return;
  board=layout(number("rows"),number("cols"));
  paint();
  $("size").textContent=board.rows+" × "+board.cols;
  $("round").textContent=number("rounds")+(number("rounds")===1?" round":" rounds");
  if(!records.length)showStats();
}

function showStats(){
  const m=metrics(records);
  const input=records[0]?.mode || mode();
  $("count").textContent=m.count+(m.count===1?" round":" rounds");
  $("accuracy").textContent=m.count?(100*m.accuracy).toFixed(1).replace(/\.0$/,"")+"%":"—";
  $("hits").textContent=m.hits+" / "+m.count+" correct";
  $("median").textContent=duration(m.median);
  $("mean").textContent=duration(m.mean);
  $("p95").textContent=duration(m.p95);
  $("samples").textContent=m.clicks+(m.clicks===1?" click":" clicks");
  const real=records.length?records[0].mouse==="real":(run?.mouse??$("mouse").checked);
  const start={voice:"End of speech",typed:"Send",auto:"Automatic send"}[input];
  $("timing").textContent=start+(real?" to the browser’s real click.":" to simulated grid click.")+" Rounds without clicks affect accuracy only.";
  $("export").disabled=!m.count;
  $("empty").hidden=!!m.count;
  $("breakdown").textContent=!m.count?"":colors.map(c=>{
    const s=metrics(records.filter(r=>r.target===c));
    return title(c)+" "+s.hits+"/"+s.count;
  }).join("   ·   ");
}

function log(result) {
  const row=$("log").insertRow(0);
  const add=text=>{const td=row.insertCell();td.textContent=text;return td;};
  const colored=(text,c)=>{
    const td=add(text);
    if(colors.includes(c)){const dot=document.createElement("i");dot.className=c;td.prepend(dot);}
  };
  add(result.round);
  colored(result.target?title(result.target):"Unknown",result.target);
  add(result.command || "—");
  const pos=result.actual;
  colored(pos ? title(result.clicked)+" · R"+pos.row+" C"+pos.column : "—",result.clicked);
  add(result.outcome).className=result.hit?"hit":"miss";
  add(duration(result.latencyMs));
  showStats();
}

function state(text,active=false) {
  $("state").textContent=text;
  $("state").classList.toggle("active",active);
}

function closeRound(s){
  clearTimeout(s.deadline);
  clearInterval(s.frames);
  s.sample=null;
  const ws=s.ws;
  s.ws=null;
  s.listening=false;
  ws?.close();
  document.title=originalTitle;
  canvas.classList.remove("realMouse");
}

function stop(s,reason="Stopped",error="") {
  if(!s || s!==run)return;
  run=null;
  closeRound(s);
  clearTimeout(s.next);
  s.capture?.close().catch(()=>{});
  $("trial").hidden=true;
  $("settings").hidden=false;
  $("intro").hidden=false;
  if(!s.auto)$("start").textContent=s.mouse?"Start real mouse test":"Start new test";
  $("error").hidden=!error;
  $("error").textContent=error;
  state(reason);
}

function scoreRound(s,point=null,reason="No click",now=performance.now()){
  if(run!==s || !s.ws)return;
  const result=score(board,s.target,point);
  const timing=point ? Math.round(now-s.startMs) : null;
  if(point && (!s.command || !Number.isFinite(timing) || timing<0))throw Error("Invalid click timing.");
  closeRound(s);
  const record={...result,target:s.target,targetSource:s.free?"command":"prompt",mode:s.mode,
    mouse:s.mouse?"real":"simulated",round:records.length+1,
    command:s.command,rows:board.rows,cols:board.cols,
    outcome:point?(s.target?(result.hit?"Hit":"Miss"):"Unclear color"):reason,
    latencyMs:timing,commandMs:point?Math.round(now-s.acceptedMs):null};
  records.push(record);
  paint(point,result.hit);
  log(record);
  $("progress").value=records.length;
  $("skip").disabled=true;
  $("text").disabled=true;
  $("phase").textContent=record.outcome+(point?" · "+duration(timing)+" · "+title(result.clicked):"");
  state(record.outcome);
  if(records.length===s.order.length)stop(s,"Complete");
  else s.next=setTimeout(()=>beginRound(s),1250);
}

function finishMouse(s){
  // A DOM click can arrive before the WebSocket receipt. Require both, and
  // always use the observed position and the browser's event timestamp.
  if(s.sent && s.observed)scoreRound(s,s.observed.point,"",s.observed.time);
}

function atProposal(e,s){
  if(!e.isTrusted || !document.hasFocus() || !s.proposed || e.target!==canvas)return false;
  const r=canvas.getBoundingClientRect();
  return Math.abs(e.clientX-r.left-s.proposed.x*r.width)<=3 &&
    Math.abs(e.clientY-r.top-s.proposed.y*r.height)<=3;
}

canvas.addEventListener("mousemove",e=>{
  const s=run;
  if(!s?.mouse || !s.ws || s.hovered || e.buttons || !atProposal(e,s))return;
  s.hovered=true;
  s.ws.send("hover");
});
canvas.addEventListener("click",e=>{
  const s=run;
  if(!s?.mouse || !s.ws || !s.hovered || s.observed || e.button!==0 || !atProposal(e,s))return;
  const point=canvasPoint(canvas.getBoundingClientRect(),board,e.clientX,e.clientY);
  if(!point || e.timeStamp<s.acceptedMs)return;
  s.observed={point,time:e.timeStamp};
  finishMouse(s);
});

function lostFocus(){
  if(run?.mouse && run.ws)stop(run,"Stopped","Real mouse stopped. Keep the grid tab in front.");
}
window.addEventListener("blur",lostFocus);
document.addEventListener("visibilitychange",()=>{if(document.hidden)lostFocus();});

function packet(ws,kind,time,data){
  if(ws.readyState!==WebSocket.OPEN)return;
  const header=new DataView(new ArrayBuffer(9));
  header.setUint8(0,kind);
  header.setFloat64(1,time,true);
  ws.send(new Blob([header,data]));
}

function sendCommand(s,ws,text){
  if(run!==s || s.ws!==ws || !s.listening || s.voice || !text || ws.readyState!==WebSocket.OPEN)return;
  s.listening=false;
  $("text").disabled=true;
  s.startMs=performance.now();
  ws.send(JSON.stringify({op:"command",text}));
}

function streamBoard(s,ws){
  // Only the board is captured. Begin before speech so SGLang can prefill.
  const sample=window.OffscreenCanvas && new OffscreenCanvas(canvas.width,canvas.height);
  const context=sample?.getContext("2d",{alpha:false});
  let encoding=false;
  const frame=async()=>{
    if(s.ws!==ws || encoding || ws.bufferedAmount>512*1024)return;
    encoding=true;
    const t=performance.now()/1000;
    try {
      if(context)context.drawImage(canvas,0,0);
      const blob=context ? await sample.convertToBlob({type:"image/jpeg",quality:.9})
        : await new Promise(resolve=>canvas.toBlob(resolve,"image/jpeg",.9));
      if(s.ws!==ws)return;
      if(!blob)return stop(s,"Error","Could not capture the board.");
      packet(ws,1,t,blob);
    }catch(error){
      if(s.ws===ws)stop(s,"Error",error.message);
    }finally{encoding=false;}
  };
  s.fps=IDLE_FPS;
  s.sample=(fps=s.fps,immediate=true)=>{
    if(s.ws!==ws)return;
    clearInterval(s.frames);
    s.fps=fps;
    const first=immediate ? frame() : undefined;
    s.frames=setInterval(frame,1000/fps);
    return first;
  };
  return s.sample();
}

function onEvent(s,ws,e){
  if(s.sample && e.fps && e.fps!==s.fps)s.sample(e.fps,false);
  switch(e.kind){
  case "ready":{
    if(s.listening || s.command || s.startMs!==null)return;
    // Manual rounds can wait indefinitely for the user. Auto run retains
    // the startup timeout until the agent accepts this round's command.
    if(!s.auto)clearTimeout(s.deadline);
    if(s.mouse){
      if(!e.mouseTitle || !document.hasFocus())return stop(s,"Stopped","Real mouse needs the active grid tab and an updated server.");
      document.title=e.mouseTitle;
      canvas.classList.add("realMouse");
      canvas.scrollIntoView({block:"nearest",inline:"nearest"});
    }
    s.firstFrame=streamBoard(s,ws);
    s.listening=true;
    $("skip").disabled=false;
    if(s.auto){
      state("Auto run",true);
      $("phase").textContent=s.mouse?"Checking the browser window…":"Sending the color command…";
      if(!s.mouse)s.firstFrame.then(()=>sendCommand(s,ws,s.prompt));
      break;
    }
    state(s.voice?"Listening":"Your turn",true);
    $("phase").textContent=s.voice?"Speak now. Start with “Computer”.":"Enter the command above.";
    if(!s.voice){$("text").disabled=false;$("text").focus();}
    break;
  }
  case "mouse_ready":
    if(s.auto && s.mouse)s.firstFrame.then(()=>sendCommand(s,ws,s.prompt));
    break;
  case "hearing":$("heard").textContent=e.text;break;
  case "heard":$("heard").textContent=e.text;break;
  case "command":
    if(s.command)return;
    s.listening=false;
    s.command=e.text;
    if(s.free)s.target=spokenColor(e.text);
    s.acceptedMs=performance.now();
    if(s.voice){
      if(!Number.isFinite(e.speech_end))throw Error("Missing audio timestamp.");
      s.startMs=s.capture.epoch+e.speech_end*1000;
    }
    $("heard").textContent=(s.voice?"Heard “":"Sent “")+s.command+"”";
    state("Running",true);
    clearTimeout(s.deadline);
    s.deadline=setTimeout(()=>{if(s.ws===ws)scoreRound(s,null,"Timeout");},120000);
    break;
  case "clock":
    ws.send(JSON.stringify({op:"clock",id:e.id,stamp:performance.now()/1000}));
    s.sample();
    break;
  case "refresh":s.sample();break;
  case "phase":$("phase").textContent=e.text+"…";break;
  case "proposal":
    if(s.mouse && e.action.op==="click")s.proposed=e.action;
    break;
  case "mouse_sent":
    if(!s.mouse || !s.proposed)throw Error("Unexpected mouse receipt.");
    s.sent=true;
    clearTimeout(s.deadline);
    s.deadline=setTimeout(()=>{
      if(s.ws===ws)scoreRound(s,null,"No browser click");
    },1500);
    finishMouse(s);
    break;
  case "click":
    if(s.mouse)throw Error("Missing native mouse receipt.");
    scoreRound(s,e.point);break;
  case "wait":
  case "reply":
    if(s.mouse && e.text.startsWith("Stopped."))return stop(s,"Stopped",e.text);
    $("heard").textContent=e.text;
    scoreRound(s,null,"No click");break;
  case "cancelled":stop(s,"Cancelled");break;
  case "error":stop(s,"Error",e.text);break;
  }
}

function beginRound(s){
  if(run!==s)return;
  s.command="";
  s.sent=s.hovered=false;
  s.observed=s.proposed=null;
  s.target=s.free?null:s.order[records.length];
  s.startMs=null;
  board=layout(s.rows,s.cols);
  paint();
  $("size").textContent=s.rows+" × "+s.cols;
  $("round").textContent="Round "+(records.length+1)+" of "+s.order.length;
  $("instruction").textContent=s.auto?"Automatic command":s.free?"Choose red, yellow or blue":s.voice?"Say this command":"Type this command";
  s.prompt=(s.voice?"Computer, click":"Click")+" the "+(s.target||"[color]")+" cell.";
  $("prompt").textContent=s.prompt;
  $("dot").hidden=s.free;
  $("dot").className=s.target||"";
  $("progress").max=s.order.length;
  $("progress").value=records.length;
  $("typed").hidden=s.mode!=="typed";
  $("text").disabled=true;
  $("text").value="";
  $("skip").disabled=true;
  $("phase").textContent="Preparing the agent…";
  $("heard").textContent="";
  state("Preparing");
  const ws=s.ws=new WebSocket("ws://"+location.host+"/trial");
  s.deadline=setTimeout(()=>{if(s.ws===ws)stop(s,"Error","Agent connection timed out.");},30000);
  ws.onopen=()=>{if(s.ws===ws)ws.send(JSON.stringify({width:canvas.width,height:canvas.height,mic:s.voice,mouse:s.mouse,auto:s.auto}));};
  ws.onmessage=event=>{
    if(s.ws!==ws)return;
    try {onEvent(s,ws,JSON.parse(event.data));}
    catch(error){stop(s,"Error",error.message);}
  };
  ws.onclose=()=>{if(s.ws===ws)stop(s,"Disconnected","Agent disconnected. Completed rounds are still available.");};
}

$("settings").onsubmit=async event=>{
  event.preventDefault();
  if(run)return;
  const input=mode();
  const s=run={mode:input,voice:input==="voice",auto:input==="auto",free:input!=="auto" && $("free").checked,mouse:$("mouse").checked,
    rows:number("rows"),cols:number("cols"),order:targets(number("rounds"))};
  $("settings").hidden=true;
  $("intro").hidden=true;
  $("trial").hidden=false;
  $("mouseLive").hidden=!s.mouse;
  $("skip").disabled=true;
  $("error").hidden=true;
  $("phase").textContent=s.voice?"Allow microphone access to begin.":"Connecting…";
  state("Starting");
  try{
    if(s.voice){
      const capture=s.capture=new Capture(()=>stop(s,"Error","Microphone stopped."));
      await capture.openMicrophone();
      if(run!==s)return;
      await capture.captureAudio((stamp,data)=>{
        if(s.listening && s.ws && !s.command)packet(s.ws,2,stamp,data);
      });
    }
    if(run!==s)return;
    records=[];
    $("log").replaceChildren();
    showStats();
    beginRound(s);
  }catch(error){stop(s,"Error",error.message);}
};

$("typed").onsubmit=event=>{
  event.preventDefault();
  if(run?.mode==="typed")sendCommand(run,run.ws,$("text").value.trim());
};
$("skip").onclick=()=>{if(run)scoreRound(run,null,"Skipped");};
$("stop").onclick=()=>stop(run);
window.addEventListener("pagehide",()=>stop(run));
window.addEventListener("keydown",e=>{if(e.key==="Escape")stop(run);});
$("settings").oninput=preview;
$("mouse").onchange=()=>{
  if($("error").hidden)return;
  $("error").hidden=true;
  $("error").textContent="";
  state("Ready");
};
$("export").onclick=()=>{
  const url=URL.createObjectURL(new Blob([csv(records)],{type:"text/csv;charset=utf-8"}));
  const a=document.createElement("a");
  a.href=url;
  a.download="nanomage-grid-"+Date.now()+".csv";
  a.click();
  setTimeout(()=>URL.revokeObjectURL(url),1000);
};
preview();
