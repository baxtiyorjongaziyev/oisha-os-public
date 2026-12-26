"use strict";
// Kartadagi ochiq vazifa: natija bilan yopish, muddatini koʻchirish, matnini tuzatish.
let taskButtons=[];
const TASHKENT=5*3600;
function resetTaskCards(){taskButtons=[];}
function lockTasks(locked){for(const node of taskButtons)node.disabled=locked;}
function dueInput(seconds){return seconds>0?new Date((seconds+TASHKENT)*1000).toISOString().slice(0,16):"";}
function readDue(value){
  const at=Date.parse(value+":00+05:00");
  if(!Number.isFinite(at))throw Error("Muddatni toʻliq kiriting.");
  return Math.floor(at/1000);
}
function unsavedCard(){
  try{cardPatch();return true;}catch(e){return e.message!=="O‘zgarish kiritilmadi.";}
}
function completion(result){
  const text=result.value.trim();
  if(!text)throw Error("Vazifa natijasini yozing.");
  return {result:text};
}
function rewording(task,text,due){
  const change={}, value=text.value.trim();
  if(!value)throw Error("Vazifa matnini kiriting.");
  if(value!==(task.text||"").trim())change.text=value;
  if(due.value!==dueInput(task.complete_till)){
    change.complete_till=readDue(due.value);
    if(change.complete_till<=Date.now()/1000)throw Error("Yangi muddat oʻtib ketgan.");
  }
  if(!Object.keys(change).length)throw Error("Vazifa oʻzgartirilmadi.");
  return change;
}
function taskForm(task,label,nodes,read){
  const form=el("div",undefined,"task-form"), save=el("button",label,"primary"), status=el("span",undefined,"task-form-status");
  save.type="button";status.setAttribute("role","alert");
  save.onclick=async()=>{
    try{
      // Vazifa saqlangach karta qayta ochiladi: yozilgan boshqa oʻzgarish yoʻqolmasin.
      if(unsavedCard())throw Error("Avval kartadagi boshqa oʻzgarishni saqlang.");
      await sendEdit({task_update:{id:task.id,seen_at:task.updated_at,...read()}});
    }catch(e){status.textContent=e.message;}
  };
  taskButtons.push(save,...nodes);
  form.append(...nodes,save,status);
  return form;
}
function taskCard(task,row){
  const actions=el("div",undefined,"task-actions"), place=el("div");
  const result=el("textarea");result.rows=2;result.maxLength=1000;result.placeholder="Natijani yozing";
  result.setAttribute("aria-label","Vazifa natijasi");
  const text=el("textarea");text.rows=3;text.maxLength=3000;text.value=task.text||"";
  text.setAttribute("aria-label","Vazifa matni");
  const due=el("input");due.type="datetime-local";due.value=dueInput(task.complete_till);
  due.setAttribute("aria-label","Yangi muddat, Toshkent vaqti");
  // Enter butun kartani yuborib yubormasin.
  due.onkeydown=event=>{if(event.key==="Enter")event.preventDefault();};
  const forms=[["Bajarildi",taskForm(task,"Vazifani yopish",[result],()=>completion(result)),result],
    ["Koʻchirish yoki tahrirlash",taskForm(task,"Vazifani saqlash",[due,text],()=>rewording(task,text,due)),due]];
  for(const [label,form,first] of forms){
    const button=el("button",label);button.type="button";
    button.onclick=()=>{
      const open=place.children[0]===form;
      place.replaceChildren(...(open?[]:[form]));
      if(!open)first.focus?.();
    };
    taskButtons.push(button);actions.append(button);
  }
  row.append(actions,place);
  return row;
}
