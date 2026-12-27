"use strict";

let entries=[], category="knowledge", editing=null;
const guidance={
  knowledge:"Save facts and preferences. Enabled knowledge can apply to any task in this checkout.",
  skill:"Save a procedure, its prerequisites and how to verify success. Skills are matched to the goal.",
  event:"Save a past observation. Use Remember in Recent activity or choose a compact log entry. The source stays unchanged."
};
const examples={
  knowledge:["Preferred browser","Use Chrome for browser tasks when available."],
  event:["Export completed","The export appeared in the Reports folder."],
  skill:["Show an export preview","1. Find the completed export.\n2. Open Preview.\n3. Check the filename."]
};
function showPage(memory){
  $("memoryPage").hidden=!memory;
  $("controlPage").hidden=memory;
  $("memoryTab").setAttribute("aria-pressed",memory);
  $("controlTab").setAttribute("aria-pressed",!memory);
}
async function loadNotes(){
  try{
    entries=await api("memory");
    drawNotes();
  }catch(e){notice(e.message);}
}
function drawNotes(){
  for(const button of $("categories").children){
    button.setAttribute("aria-pressed",button.dataset.kind===category);
  }
  $("categoryInfo").textContent=guidance[category];
  $("fromLog").hidden=category!=="event";
  const q=$("search").value.trim().toLowerCase();
  const shown=entries.filter(n=>n.kind===category && (n.title+" "+n.body).toLowerCase().includes(q));
  const list=$("noteList");
  list.replaceChildren();
  const top=node("div",null,"row listbar");
  top.append(node("h2","Saved entries"),node("span",String(shown.length),"number"));
  list.append(top);
  if(!shown.length){
    const empty=node("div",null,"empty");
    empty.append(icon("stack"),node("strong",q?"No matches":"No entries yet"),node("p",q?"Try another search.":"Choose New entry to save a memory."));
    list.append(empty);
    return;
  }
  for(const n of shown){
    const item=node("article",null,"note");
    const line=node("div",null,"row");
    line.append(node("h3",n.title),node("span",n.enabled?"Enabled":"Disabled",n.enabled?"badge good":"badge"));
    const actions=node("div",null,"row");
    const tools=node("div",null,"tools");
    const edit=node("button","Edit"),remove=node("button","Delete");
    edit.onclick=()=>editNote(n);
    remove.onclick=async()=>{
      if(!confirm("Delete “"+n.title+"” from agent memory?"))return;
      try{
        await api("memory/delete",{id:n.id,version:n.version});
        if(editing?.id===n.id)closeEditor();
        $("saveResult").textContent="Entry deleted.";
        await loadNotes();
      }catch(e){notice(e.message);}
    };
    tools.append(edit,remove);
    actions.append(node("time",new Date(n.updated*1000).toLocaleString()),tools);
    item.append(line,node("p",n.body),actions);
    list.append(item);
  }
}
function closeEditor(){
  editing=null;
  $("editNote").hidden=true;
  $("editNote").reset();
}
function editNote(note={}){
  if(!$("editNote").hidden && !confirm("Discard the current draft?"))return;
  editing=note;
  $("saveResult").textContent="";
  $("editorTitle").textContent=note.id?"Edit entry":"New entry";
  $("kind").value=note.kind||category;
  $("noteTitle").value=note.title||"";
  $("noteBody").value=note.body||"";
  $("useNote").checked=note.enabled===undefined?category!=="event":!!note.enabled;
  $("editNote").hidden=false;
  $("kind").onchange();
  $("noteTitle").focus();
}
function rememberJob(job){
  category="event";
  showPage(true);
  loadNotes();
  const actions=job.actions.map(a=>a.op+" · "+label(a.state)).join("\n");
  const exchange=(job.turns||[]).map(t=>(t.role==="assistant"?"NanoMage":"You")+" · "+t.text);
  editNote({title:job.goal.slice(0,100),body:[job.goal,...exchange,actions,"Result · "+label(job.result)].filter(Boolean).join("\n"),enabled:false});
}
$("kind").onchange=()=>{
  const [title,body]=examples[$("kind").value];
  $("noteTitle").placeholder=title;
  $("noteBody").placeholder=body;
};
$("editNote").onsubmit=async e=>{
  e.preventDefault();
  const data={kind:$("kind").value,title:$("noteTitle").value.trim(),body:$("noteBody").value.trim(),enabled:$("useNote").checked};
  if(editing?.id)Object.assign(data,{id:editing.id,version:editing.version});
  $("saveNote").disabled=true;
  try{
    await api("memory/save",data);
    category=data.kind;
    $("search").value="";
    closeEditor();
    notice("");
    $("saveResult").textContent=data.enabled?"Saved. Available for the next action.":"Saved as disabled.";
    await loadNotes();
  }catch(e){notice(e.message);}
  finally{$("saveNote").disabled=false;}
};
$("memoryTab").onclick=()=>{showPage(true);loadNotes();};
$("controlTab").onclick=()=>showPage(false);
$("reloadNotes").onclick=loadNotes;
$("addNote").onclick=()=>editNote();
$("cancelEdit").onclick=closeEditor;
$("search").oninput=drawNotes;
for(const button of $("categories").children)button.onclick=()=>{
  category=button.dataset.kind;
  $("search").value="";
  $("saveResult").textContent="";
  drawNotes();
};
$("importLog").onclick=()=>$("logFile").click();
$("logFile").onchange=async()=>{
  const file=$("logFile").files[0];
  if(!file)return;
  const select=$("logEvents");
  select.hidden=true;
  try{
    if(file.size>5_000_000)throw Error("Choose a compact JSONL log under 5 MB.");
    const rows=(await file.text()).split(/\r?\n/).filter(l=>l.trim()).map(l=>JSON.parse(l))
      .filter(e=>e && typeof e.text==="string" && e.text.trim());
    if(!rows.length)throw Error("No readable text events in that file.");
    select.replaceChildren(new Option("Choose an event to review…",""));
    rows.forEach((e,i)=>select.add(new Option((e.t??"")+"s · "+e.kind+" · "+e.text.slice(0,70),String(i))));
    select.onchange=()=>{
      if(select.value==="")return;
      const e=rows[Number(select.value)];
      editNote({title:(file.name+" · "+e.t+"s · "+e.kind).slice(0,100),body:e.text.slice(0,3000),enabled:false});
      select.value="";
    };
    select.hidden=false;
    notice("");
  }catch(e){notice("Unable to read event log. "+e.message);}
  finally{$("logFile").value="";}
};
