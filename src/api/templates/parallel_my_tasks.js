"use strict";
// “Mening vazifalarim”: ochiq vazifalar kunlar boʻyicha. Bosilsa bitim kartasi ochiladi.
const myTaskGroups={overdue:"Muddati oʻtgan",today:"Bugun",tomorrow:"Ertaga",later:"Keyinroq"};
let myTaskGroup=null, myTaskVersion=0, myTaskShown=0;
function myTasksOpen(){return document.body?.dataset?.view==="tasks";}
function myTaskRow(task){
  const row=el("li"), open=el("button",undefined,"my-task"+(task.due && task.due<Date.now()/1000?" my-task-late":""));
  open.type="button";open.onclick=()=>{showPane("feed");return openLead(task.lead_id);}; // telefonda vazifalar shu boʻlimda
  open.append(el("span",task.due?time(task.due):"Muddatsiz","my-task-due"),el("strong",task.lead_name||"Bitim #"+task.lead_id),
    el("span",task.text||"Matnsiz vazifa","my-task-text"));
  const notes=[task.seller?"Sotuvchi: "+task.seller:"",task.closed?"Bitim yopilgan":""].filter(Boolean);
  if(notes.length)open.append(el("span",notes.join(" · "),"subtle"));
  row.append(open);
  return row;
}
function renderMyTasks(result,more){
  $("my-task-groups").replaceChildren(...Object.entries(myTaskGroups).map(([key,label])=>{
    const button=el("button",label+" · "+result.counts[key]);button.type="button";
    button.setAttribute("aria-pressed",String(key===result.group));
    button.onclick=()=>{myTaskGroup=key;showMyTasks();};
    return button;
  }));
  $("my-task-seller-box").hidden=!result.sellers;
  if(result.sellers)options($("my-task-seller"),result.sellers,"Barcha sotuvchilar");
  const list=$("my-task-list"), rows=result.items.map(myTaskRow);
  if(more)list.append(...rows);else list.replaceChildren(...rows);
  myTaskShown=result.offset+rows.length;
  const total=result.counts[result.group];
  $("my-task-status").textContent=total?myTaskShown+" / "+total+" ta vazifa":"Bu boʻlimda ochiq vazifa yoʻq.";
  $("my-task-more").hidden=!rows.length || myTaskShown>=total;
}
async function loadMyTasks(more=false){
  const version=++myTaskVersion, seller=$("my-task-seller").value, first=myTaskGroup===null;
  const group=myTaskGroup||"overdue";
  try{
    const result=await request("/my-tasks?group="+group+"&offset="+(more?myTaskShown:0)+(seller?"&seller="+encodeURIComponent(seller):""));
    if(version!==myTaskVersion)return;
    myTaskGroup=group;
    // Birinchi ochilishda boʻsh boʻlim emas, ishi bor birinchi boʻlim koʻrinsin.
    const busy=Object.keys(myTaskGroups).find(key=>result.counts[key]);
    if(first && busy && busy!==group){myTaskGroup=busy;return loadMyTasks();}
    renderMyTasks(result,more);
  }catch(e){
    if(version!==myTaskVersion)return;
    if([401,403].includes(e.status))return resetConsole();
    $("my-task-status").textContent=e.message;
  }
}
// Roʻyxat pastga ochilgan boʻlsa, davriy yangilanish uni boshiga qaytarmaydi.
function refreshMyTasks(){if(myTasksOpen() && myTaskShown<=50)showMyTasks();}
function showMyTasks(){loadMyTasks().catch(()=>error("Vazifalarni yangilab boʻlmadi."));}
document.getElementById("my-task-more").onclick=()=>loadMyTasks(true);
document.getElementById("my-task-seller").onchange=showMyTasks;
