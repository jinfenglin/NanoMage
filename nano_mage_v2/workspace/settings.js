import {icon} from "./icons.js";

const $=id=>document.getElementById(id);
const endpoint="/desktop/config";

// Labels and guidance live here. The server supplies all defaults and limits.
const groups=[
  {title:"Planning & execution",glyph:"route",rows:[
    ["max_actions","Actions per goal","Total inputs allowed before NanoMage stops to check with you."],
    ["max_burst","Actions per burst","How many steps the model may propose together. Each step is checked before the next."],
    ["full_reviews","Full reviews per step","More attempts give slow screens time to update. Checks never replay an input."],
    ["turn_timeout","Turn timeout","Time allowed for one turn, including planning, input and verification.","s"]
  ]},
  {title:"Performance & context",glyph:"pulse",rows:[
    ["task_fps","Active capture rate","Target frame rate during a task. Higher rates can increase CPU use.","fps"],
    ["history_turns","Recent conversation","Previous exchanges included in desktop prompts. Set to zero to omit this history.","turns"],
    ["focus_settle_ms","Keyboard focus stability","How long a new field must stay focused before typing in Live control.","ms"],
    ["prefill","Visual prefill","Prepare stable frames while idle to speed up the next request. Uses local compute."]
  ]}
];

function row([name,label,description,unit],limits){
  const id="cfg-"+name;
  const {min,max}=limits[name];
  const toggle=min===undefined;
  const hint=toggle?"":' <span>'+min+'–'+max+(unit?" "+unit:"")+'</span>';
  const control=toggle?
    '<input type="checkbox" role="switch" class="config-switch" id="'+id+'" name="'+name+'" aria-describedby="'+id+'-info">':
    '<div class="config-stepper">'+
    '<button type="button" data-delta="-1" aria-label="Decrease '+label+'">−</button>'+
    '<input type="number" inputmode="numeric" id="'+id+'" name="'+name+'" required min="'+min+'" max="'+max+'" step="1" aria-describedby="'+id+'-info">'+
    '<button type="button" data-delta="1" aria-label="Increase '+label+'">+</button></div>';
  return '<div class="config-row"><div><label for="'+id+'">'+label+'</label>'+
    '<p id="'+id+'-info">'+description+hint+'</p></div>'+control+'</div>';
}

export function configuration(){
  const form=$("settingsForm"),fields=$("settingsFields"),status=$("settingsStatus");
  const save=$("saveSettings"),reset=$("defaults"),discard=$("discardSettings"),retry=$("reloadSettings");
  let saved=null,defaults=null,busy=false,dirty=false,repair=false;
  const inputs=()=>Array.from(fields.querySelectorAll("input"));
  function announce(message,state=""){
    status.textContent=message;
    status.dataset.state=state;
  }
  function read(input){
    return input.type==="checkbox"?input.checked:input.valueAsNumber;
  }
  function update(){
    const controls=inputs();
    dirty=repair||controls.some(input=>read(input)!==saved[input.name]);
    const invalid=controls.find(input=>!input.validity.valid);
    for(const input of controls){
      input.disabled=busy;
      input.closest(".config-row").classList.toggle("modified",read(input)!==saved[input.name]);
      if(input.type==="checkbox")continue;
      input.setAttribute("aria-invalid",String(!input.validity.valid));
      const value=read(input);
      input.previousElementSibling.disabled=busy||value<=Number(input.min);
      input.nextElementSibling.disabled=busy||value>=Number(input.max);
    }
    reset.disabled=busy||controls.every(input=>read(input)===defaults[input.name]);
    discard.disabled=busy||!dirty||repair;
    save.disabled=busy||!dirty||!!invalid;
    if(invalid){
      announce(invalid.labels[0].textContent+" must be a whole number from "+invalid.min+" to "+invalid.max+".","error");
    }else if(repair)announce("Saved settings are invalid. Save to replace them.","error");
    else if(dirty)announce("Unsaved changes","dirty");
    else announce("All changes saved");
  }
  function fill(values){
    for(const input of inputs()){
      if(input.type==="checkbox")input.checked=values[input.name];
      else input.value=values[input.name];
    }
    update();
  }
  async function open(){
    if(busy||dirty)return;
    busy=true;
    retry.hidden=true;
    announce("Loading settings…");
    if(saved)update();
    try{
      const response=await fetch(endpoint,{cache:"no-store"});
      if(!response.ok)throw Error();
      const data=await response.json();
      fields.innerHTML=groups.map(group=>
        '<section class="config-group"><h2>'+icon(group.glyph)+group.title+'</h2>'+
        group.rows.map(item=>row(item,data.limits)).join("")+'</section>'
      ).join("");
      saved=data.values;
      defaults=data.defaults;
      repair=!!data.warning;
      busy=false;
      fill(saved);
      if(!repair)announce("Saved locally");
    }catch{
      busy=false;
      retry.hidden=false;
      announce("Couldn’t load settings. Check the local server.","error");
    }
  }
  fields.addEventListener("input",update);
  fields.addEventListener("click",event=>{
    const button=event.target.closest("button[data-delta]");
    if(!button||button.disabled)return;
    const input=button.parentElement.querySelector("input");
    if(!input.validity.valid)input.value=saved[input.name];
    input.stepUp(Number(button.dataset.delta));
    update();
  });
  reset.onclick=()=>fill(defaults);
  discard.onclick=()=>fill(saved);
  retry.onclick=open;
  form.onsubmit=async event=>{
    event.preventDefault();
    if(busy||save.disabled||!form.reportValidity())return;
    const values=Object.fromEntries(inputs().map(input=>[input.name,read(input)]));
    busy=true;
    update();
    announce("Saving…");
    try{
      const response=await fetch(endpoint,{
        method:"PUT",headers:{"Content-Type":"application/json"},body:JSON.stringify(values)
      });
      if(!response.ok)throw Error();
      saved=(await response.json()).values;
      repair=false;
      busy=false;
      fill(saved);
      announce("Saved for new sessions","saved");
    }catch{
      busy=false;
      update();
      announce("Couldn’t save settings. Your edits are still here.","error");
    }
  };
  window.addEventListener("beforeunload",event=>{
    if(dirty){event.preventDefault();event.returnValue=true;}
  });
  return {open};
}
