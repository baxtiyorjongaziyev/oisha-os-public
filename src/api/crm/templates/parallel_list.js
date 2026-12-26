"use strict";
// Telefonda roʻyxat koʻrinishi: hamma bosqichdagi bitimlar bitta uzun roʻyxatda, amoCRM ilovasidagi kabi.
const LIST_KEY="oisha-crm-list";
const phoneScreen=globalThis.matchMedia?.("(max-width:680px)");
let wantsList=false;
// Xotira yopiq boʻlsa, tanlov faqat shu ochilishda amal qiladi.
try{wantsList=localStorage.getItem(LIST_KEY)==="1";}catch(e){wantsList=false;}

function listMode(){return wantsList && !!phoneScreen?.matches;}
function taskText(details){
  if(!details || !("due_at" in details))return null;
  const due=details.due_at, now=Date.now()/1000;
  if(due===null)return ["none","Vazifa yoʻq"];
  const days=dayStart(now)-dayStart(due);
  if(due<now)return ["late",days?days+" kun kechikkan":"Bugun kechikkan"];
  return days?null:["today","Vazifa bugunga"];
}
function listRow(lead,stage){
  const row=leadCard(lead), line=el("span",undefined,"row-stage"), dot=el("span",undefined,"sheet-dot");
  if(/^#[0-9a-f]{6}$/i.test(stage?.color||""))dot.style.backgroundColor=stage.color;
  line.append(dot,el("span",stage?.title||"Bosqich nomaʼlum","row-stage-name"));
  const task=taskText(data.cards?.[lead.id]);
  if(task)line.append(el("span",task[1],"row-task row-task-"+task[0]));
  row.prepend(line);
  return row;
}
function leadList(stages,leads){
  const byKey=new Map(stages.map(s=>[s.pipeline_id+":"+s.id,s]));
  // Tekshiruv rejimida server tartibi saqlanadi: eng kechikkani birinchi.
  const ordered=gapsOnly?leads:[...leads].sort((a,b)=>(b.created_at||0)-(a.created_at||0));
  const list=el("section",undefined,"lead-list");
  list.setAttribute("aria-label","Bitimlar roʻyxati");
  list.append(...ordered.map(l=>listRow(l,byKey.get(l.pipeline_id+":"+shownStage(l)))));
  return list;
}
function showLayout(){
  const on=listMode();
  $("board").setAttribute("data-layout",on?"list":"columns");
  $("list-toggle").textContent=on?"Ustunlar":"Roʻyxat";
}
function toggleList(){
  wantsList=!wantsList;
  try{localStorage.setItem(LIST_KEY,wantsList?"1":"0");}catch(e){/* tanlov saqlanmaydi, koʻrinish baribir oʻzgaradi */}
  $("board").scrollTop=0;
  renderBoard();
}
phoneScreen?.addEventListener?.("change",()=>renderBoard());
