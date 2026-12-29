import {icon} from "./icons.js";

const $=id=>document.getElementById(id);

export function conversation(onSend,onChange){
  const feed=$("messages"),input=$("input"),intent=$("intent"),form=$("command");
  const atBottom=()=>feed.scrollHeight-feed.clientHeight-feed.scrollTop<26;
  const latest=()=>{feed.scrollTop=feed.scrollHeight;$("latest").hidden=true;};
  let asking=false,history=[],request=null;

  function add(role,text){
    const follow=atBottom()||role!=="agent";
    const el=document.createElement("article");
    el.className="message "+(role==="agent"?"reply":"outgoing");
    el.setAttribute("aria-label",role==="agent"?"NanoMage":role==="voice"?"You, by voice":"You");
    if(role==="agent"){
      const image=document.createElement("img");
      image.src="/desktop/mark.svg";image.alt="NanoMage";el.append(image);
    }
    const bubble=document.createElement("p");
    if(role==="voice")bubble.innerHTML=icon("mic");
    bubble.append(document.createTextNode(text));
    el.append(bubble);
    feed.append(el);
    while(feed.childElementCount>120)feed.firstElementChild.remove();
    if(follow)latest();
    else $("latest").hidden=false;
    onChange();
    return bubble;
  }
  function resize(){
    $("send").disabled=!input.value.trim()||(asking&&intent.value==="ask");
    if(!input.clientWidth)return;
    const follow=atBottom();
    input.style.height="auto";
    input.style.height=Math.min(112,input.scrollHeight)+"px";
    if(follow)latest();
  }
  function update(){
    const ask=intent.value==="ask";
    input.placeholder=ask?"Ask NanoMage a question…":
      intent.value==="answer"?"Answer NanoMage…":intent.value==="replace"?"Replace the current task…":"Describe a task or ask about the screen…";
    $("answerState").textContent=asking?"Answering…":ask?"Chat only · No actions":"";
    resize();
    onChange();
  }
  function options(mode){
    const wasAsking=input.value.length>0&&intent.value==="ask";
    const choices={ask:"Ask",command:"Command",answer:"Reply",replace:"New task"};
    const modes={idle:["ask"],ready:["command","ask"],busy:["ask","replace"],wait:["answer","ask","replace"]}[mode];
    intent.replaceChildren(...modes.map(key=>new Option(choices[key],key)));
    if(wasAsking)intent.value="ask";
    intent.disabled=modes.length===1;
    update();
  }
  function draft(text,type){
    if(text!==undefined)input.value=text;
    if(type&&[...intent.options].some(o=>o.value===type))intent.value=type;
    update();
    input.focus();
    input.setSelectionRange(input.value.length,input.value.length);
  }
  function busy(value){
    asking=value;
    update();
  }

  // With no screen connected, reuse the ordinary text-only chat service.
  async function textOnly(text){
    if(asking)return;
    const controller=request=new AbortController();
    busy(true);add("typed",text);
    const row=add("agent","Thinking…");
    let answer="";
    try{
      const response=await fetch("/chat",{method:"POST",headers:{"Content-Type":"application/json"},
        body:JSON.stringify({history,model:"fast",text}),signal:controller.signal});
      if(!response.ok)throw Error("The local chat request failed.");
      const reader=response.body.pipeThrough(new TextDecoderStream()).getReader();
      let buffer="",complete=false;
      while(!complete&&request===controller){
        const part=await reader.read();
        if(part.done)break;
        buffer+=part.value;
        const lines=buffer.split("\n");buffer=lines.pop();
        for(const line of lines){
          const data=JSON.parse(line);
          if(data.error)throw Error(data.error);
          if(data.done){complete=true;break;}
          const follow=atBottom();
          answer+=data.text||"";row.textContent=answer;
          if(follow)latest();
          onChange();
        }
      }
      if(!complete||!answer)throw Error("No complete reply received.");
      history=[...history,[text,answer]].slice(-12);
    }catch(e){
      row.textContent=controller.signal.aborted?"Reply interrupted.":e.message;
    }finally{
      if(request===controller){request=null;busy(false);}
    }
  }
  function interrupt(){
    request?.abort();
    request=null;busy(false);
  }
  form.onsubmit=e=>{
    e.preventDefault();
    const text=input.value.trim();
    if(!text||(asking&&intent.value==="ask"))return;
    const mode=intent.value;
    input.value="";resize();
    onSend(text,mode);onChange();
  };
  input.onkeydown=e=>{
    if(e.key==="Enter"&&!e.shiftKey&&!e.isComposing&&e.keyCode!==229){
      e.preventDefault();
      if(!e.repeat)form.requestSubmit();
    }
  };
  input.oninput=()=>{resize();onChange();};
  intent.onchange=()=>{update();input.focus();};
  window.addEventListener("resize",resize);
  feed.onscroll=()=>{$("latest").hidden=atBottom();};
  $("latest").onclick=latest;
  $("growChat").onclick=()=>{
    const follow=atBottom();
    const larger=$("targetPanel").classList.toggle("reading");
    const b=$("growChat");
    b.setAttribute("aria-expanded",String(larger));
    b.title=larger?"Show screen and chat":"Expand chat";
    b.setAttribute("aria-label",b.title);
    b.innerHTML=icon(larger?"shrink":"expand");
    if(follow)latest();
  };
  return {add,options,draft,resize,latest,busy,textOnly,interrupt,
    getHistory:()=>history,setHistory:pairs=>{history=pairs;}};
}
