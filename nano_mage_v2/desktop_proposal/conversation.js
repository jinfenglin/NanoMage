// Both layouts use the same transcript and draft. No messages leave this tab.
icons.chat=stroke("M6 19 3 22V6a3 3 0 0 1 3-3h12a3 3 0 0 1 3 3v10a3 3 0 0 1-3 3ZM7 9h10M7 13h6");

function setupConversation(){
  const panel=$("conversation"), quick=$("quickChat"), feed=$("messages"), input=$("input");
  const expand=$("growChat");
  const status={
    opening:"I’ll open Chrome, then go to YouTube.",
    focusing:"Chrome is open. I’m focusing the address bar.",
    typing:"The address bar is ready. I’ll type youtube.com.",
    checking:"Chrome is open. I’m checking the address before pressing Return.",
    entering:"The address was correct. I pressed Return and I’m checking the page.",
    done:"YouTube is open in Chrome. I verified that the page loaded.",
    ask:"Your current tab contains a document. Should I use a new tab or the current one?",
    miss:"I didn’t hear “Computer”, so I left the desktop alone. You can edit the transcript or try again.",
    timeout:"I waited nine seconds for the screen to update. I stopped before sending any input.",
    ready:"What would you like to do? Try “Open Chrome and go to YouTube”.",
    preview:"In Preview, I’d start by clicking Chrome in the Dock. I haven’t sent any input.",
    paused:"Paused. I’ll check the screen again before I continue.",
    stopped:"I stopped the task and cleared the remaining actions. Earlier inputs may have taken effect.",
    listening:"I’m listening for a voice command.",
    ended:"The session has ended. Screen capture and the microphone are off."
  };

  const atBottom=()=>feed.scrollHeight-feed.clientHeight-feed.scrollTop<22;
  function latest(){
    feed.scrollTop=feed.scrollHeight;
    $("latest").hidden=true;
  }
  function add(role,text){
    const follow=atBottom()||role!=="agent";
    const el=document.createElement("article");
    el.className="message "+(role==="agent"?"reply":"outgoing");
    el.setAttribute("aria-label",role==="agent"?"NanoMage":role==="voice"?"You, by voice":"You");
    if(role==="agent"){
      const image=document.createElement("img");
      image.src="mark.svg";image.alt="NanoMage";el.append(image);
    }
    const bubble=document.createElement("p");
    if(role==="voice")bubble.innerHTML=icon("mic");
    bubble.append(document.createTextNode(text));
    el.append(bubble);
    feed.append(el);
    if(feed.childElementCount>120)feed.firstElementChild.remove();
    if(follow)latest();
    else $("latest").hidden=false;
  }
  const reply=text=>add("agent",text);
  const user=(text,by="Typed")=>add(by==="Voice"?"voice":"user",text);
  function update(which){
    if(which==="opening"&&labels[0]!=="Open Chrome"){
      reply(keys[0]?"I’ll open YouTube in a new tab and leave your document open.":"I’ll use the current tab for YouTube.");
    }else if(status[which])reply(status[which]);
  }
  function reset(which){
    feed.replaceChildren();
    if(which!=="miss"&&which!=="ready")user(which==="ask"?"Open YouTube":goal,"Voice");
    update(which);
    latest();
  }

  function answer(raw){
    // Replies describe only visible state in the scripted example.
    const q=raw.trim().toLowerCase();
    if(/^(hi|hey|hello|你好)[!.? ]*$/.test(q)){
      reply("Hi! Ask about the current task, or try “Open Chrome and go to YouTube”.");
    }else if(/^(thanks|thank you|谢谢)[!. ]*$/.test(q)){
      reply("You’re welcome.");
    }else if(state==="checking"&&/\b(why|waiting|wait)\b/.test(q)){
      reply("Sending text doesn’t confirm where it landed. I’ll check the address bar in the next screen update before pressing Return.");
    }else if(state==="checking"&&/\b(next|progress|steps)\b/.test(q)){
      reply("I’m checking the address in Chrome. Next I’ll press Return and verify the YouTube page opened.");
    }else if(/\b(why|what|where|which|how|did|have|will|status|progress|happened|doing|failed|error|explain)\b|[?？]|为什么|进度|怎么/.test(q)){
      update(state);
    }else{
      reply("This prototype can show the Chrome walkthrough and answer questions about its progress. Try “What are you doing?”");
    }
  }

  function resize(){
    $("send").disabled=input.disabled||!input.value.trim();
    if(!input.clientWidth)return;
    const follow=atBottom();
    input.style.height="auto";
    input.style.height=Math.min(112,input.scrollHeight)+"px";
    if(follow)latest();
  }
  function focus(){
    resize();
    input.focus();
    input.setSelectionRange(input.value.length,input.value.length);
  }
  function showCompact(){
    quick.append(panel);
    quick.showModal();
    focus();
    latest();
  }
  quick.onclose=()=>{
    $("chatDock").prepend(panel);
    resize();
  };
  quick.onclick=e=>{if(e.target===quick)quick.close();};
  $("closeChat").onclick=()=>quick.close();
  expand.onclick=()=>{
    const follow=atBottom();
    const larger=$("display").classList.toggle("reading");
    expand.setAttribute("aria-expanded",String(larger));
    expand.title=larger?"Show screen and chat":"Expand chat";
    expand.setAttribute("aria-label",expand.title);
    expand.innerHTML=icon(larger?"shrink":"expand");
    if(follow)latest();
  };
  feed.onscroll=()=>{$("latest").hidden=atBottom();};
  $("latest").onclick=latest;
  input.oninput=resize;
  input.onkeydown=e=>{
    if(e.key==="Enter"&&!e.shiftKey&&!e.isComposing&&e.keyCode!==229){
      e.preventDefault();
      if(!e.repeat&&input.value.trim())$("command").requestSubmit();
    }
  };
  window.addEventListener("resize",resize);
  return {user,reply,answer,reset,update,focus,resize,showCompact,latest};
}
