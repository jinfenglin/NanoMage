import {desktop} from "/agent.js";
const get=id=>document.getElementById(id);
const input=document.querySelector("textarea"), form=document.querySelector("form");
const log=get("messages"), models=document.querySelectorAll("[data-role]");
const names={fast:"Mage-VL",slow:"Qwen3"};
let model=document.documentElement.dataset.model;
let request=null, history=[];

for(let i=0;i<34;i++){
  const t=i/33;
  const line=document.createElementNS("http://www.w3.org/2000/svg","path");
  line.setAttribute("d",[
    "M",16+32*t,77-36*t,
    "C",93,180-224*t,104,-71+248*t,170,65+8*t,
    "S",245,189-245*t,324-33*t,58+38*t
  ].join(" "));
  get("wave").querySelector("g").append(line);
}

function refresh(){
  const busy=!!request, connected=agent.connected();
  get("agent").disabled=busy;
  get("agent").setAttribute("aria-pressed",String(connected));
  get("headline").textContent=connected?"What should I do?":"How can I help?";
  get("introText").textContent=connected?"Ask about the screen or describe a task. Send a follow-up to interrupt.":"Switch models anytime. Both share this conversation.";
  for(const button of models){
    button.setAttribute("aria-pressed",String(button.dataset.role===model));
    button.disabled=busy||connected;
  }
  get("arrow").toggleAttribute("hidden",busy);
  get("stop").toggleAttribute("hidden",!busy);
  get("send").disabled=!busy&&!input.value.trim();
  get("send").setAttribute("aria-label",busy?"Stop reply":"Send message");
  input.placeholder=connected?"Ask about the screen or give a command…":"Message "+names[model]+"…";
  get("intro").hidden=!!log.childElementCount;
  log.hidden=!log.childElementCount;
}
function resize(){
  input.style.height="auto";
  input.style.height=input.scrollHeight+"px";
  refresh();
}
function bubble(text,assistant=false){
  const row=document.createElement("article"), body=document.createElement("p");
  row.className=assistant?"pending":"user";
  if(assistant){
    const label=document.createElement("strong");
    label.textContent=names[model];
    row.append(label);
  }
  body.textContent=text;
  row.append(body);
  log.append(row);
  return body;
}
function stop(){
  request?.abort();
  request=null;
  refresh();
}
for(const button of models)button.onclick=()=>{
  model=button.dataset.role;
  refresh();
  input.focus();
};
get("new").onclick=()=>{
  agent.disconnect();
  stop();
  history=[];
  log.replaceChildren();
  get("error").hidden=true;
  input.value="";
  resize();
  input.focus();
};
input.oninput=resize;
input.onkeydown=event=>{
  if(event.key==="Enter"&&!event.shiftKey&&!event.isComposing){
    event.preventDefault();
    if(!request)form.requestSubmit();
  }
};
form.onsubmit=async event=>{
  event.preventDefault();
  if(request){stop();return;}
  const text=input.value.trim();
  if(!text)return;
  if(agent.connected()){
    agent.send(text);input.value="";resize();return;
  }
  const controller=request=new AbortController();
  get("error").hidden=true;
  bubble(text);
  const reply=bubble("Thinking…",true);
  let answer="", buffer="", complete=false;
  input.value="";
  resize();
  input.focus();
  log.scrollTop=log.scrollHeight;
  try{
    const response=await fetch("/chat",{method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({model,text,history}),signal:controller.signal});
    if(!response.ok)throw Error("Request rejected. Try a shorter message.");
    const reader=response.body.pipeThrough(new TextDecoderStream()).getReader();
    while(true){
      const {value,done}=await reader.read();
      if(done||request!==controller)break;
      buffer+=value;
      const lines=buffer.split("\n");
      buffer=lines.pop();
      for(const line of lines){
        const data=JSON.parse(line);
        if(data.error)throw Error(data.error);
        if(data.done){complete=true;break;}
        const follow=log.scrollHeight-log.clientHeight-log.scrollTop<70;
        answer+=data.text;
        reply.parentElement.classList.remove("pending");
        reply.textContent=answer;
        if(follow)log.scrollTop=log.scrollHeight;
      }
      if(complete)break;
    }
    if(!complete)throw Error("The response ended early.");
    history=[...history,[text,answer]].slice(-12);
  }catch(err){
    if(!answer)reply.textContent="";
    const note=document.createElement("small");
    note.textContent=controller.signal.aborted?"Reply stopped":"Reply incomplete";
    reply.parentElement.append(note);
    if(!controller.signal.aborted){
      get("error").hidden=false;
      get("error").textContent=err.message;
      if(!input.value)input.value=text;
    }
  }finally{
    if(request===controller){request=null;resize();}
  }
};
const agent=desktop({refresh,selectFast:()=>{model="fast";},
  getHistory:()=>history,setHistory:pairs=>{history=pairs;},say:(text,kind)=>{
  const body=bubble(text,kind==="agent");
  body.parentElement.className=kind;
  refresh();
  log.scrollTop=log.scrollHeight;
}});
get("dismiss").onclick=()=>get("setup").close();
refresh();
