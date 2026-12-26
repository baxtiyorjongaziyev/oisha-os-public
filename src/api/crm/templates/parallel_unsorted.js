"use strict";
// amoCRMʼdagi "Неразобранное": hali qabul qilinmagan arizalar, birinchi ustunda.
const UNSORTED_STALE=1800;
function unsortedColumn(pipeline,seller,showEmpty){
  const inbox=data.unsorted;
  // Yangi arizada sotuvchi yoʻq, shuning uchun sotuvchi filtri tanlansa ustun chiqmaydi.
  if(!inbox || gapsOnly || seller || !pipeline || (!inbox.items.length && !showEmpty))return null;
  const col=el("section",undefined,"column unsorted"),head=el("div",undefined,"column-head");
  head.append(el("h2","Saralanmagan"),el("p",inbox.total+" ta ariza","stage-amount"));
  if(Date.now()/1000-inbox.checked_at>UNSORTED_STALE)
    head.append(el("p","Oxirgi tekshiruv "+time(inbox.checked_at),"unsorted-stale"));
  col.append(head,...inbox.items.map(unsortedCard));
  return col;
}
function unsortedCard(item){
  const card=el("article",undefined,"unsorted-card"),top=el("span",undefined,"card-top");
  top.append(el("span",item.source,"card-contact"),el("span",shortDate(item.created_at),"card-date"));
  const name=item.name||"Ismi koʻrsatilmagan";
  let title=el("strong",name,"card-title");
  if(data.source_url && item.lead_id){
    title=el("a",name,"card-title");
    title.href=data.source_url+"/leads/detail/"+item.lead_id;
    title.target="_blank";title.rel="noopener noreferrer";title.title="amoCRMʼda ochish";
  }
  card.append(top,title);
  if(item.text)card.append(el("p",item.text,"unsorted-text"));
  if(item.operation){
    card.append(el("span",operationText(item.operation),"pending"));
    if(data.unsorted.can_act && ["queued","uncertain","conflict"].includes(item.operation.state))
      card.append(unsortedButton("Bekor qilish",()=>discardUnsorted(item.operation.id)));
  }else if(data.unsorted.can_act && item.lead_id){
    const actions=el("div",undefined,"unsorted-actions");
    actions.append(unsortedButton("Qabul qilish",()=>askUnsorted(item,name,"accept"),"unsorted-accept"),
      unsortedButton("Rad etish",()=>askUnsorted(item,name,"decline"),"unsorted-decline"));
    card.append(actions);
  }
  return card;
}
function unsortedButton(text,action,cls){
  const button=el("button",text,cls);
  button.type="button";
  button.onclick=action;
  return button;
}
function askUnsorted(item,name,action){
  const accept=action==="accept", dialog=el("dialog",undefined,"unsorted-dialog");
  const status=el("p");status.setAttribute("role","status");
  const cancel=unsortedButton("Orqaga",()=>dialog.close());
  const confirm=unsortedButton(accept?"Qabul qilish":"Rad etish",async()=>{
    confirm.disabled=cancel.disabled=true;
    status.textContent="Saqlanmoqda…";
    try{await sendUnsorted(item,name,action);dialog.close();}
    catch(e){
      if([401,403].includes(e.status))return resetConsole();
      status.textContent=e.status?e.message:"Natija nomaʼlum. Oʻzgarishlar holatini tekshiring.";
      cancel.disabled=false;
    }
  },accept?"primary":"unsorted-danger");
  const actions=el("div",undefined,"unsorted-actions");
  actions.append(cancel,confirm);
  dialog.append(el("h2",accept?"Arizani qabul qilasizmi?":"Arizani rad etasizmi?"),
    el("p",accept?"“"+name+"” bitim boʻlib “"+(data.unsorted.target?stageName(data.unsorted.target):"birinchi")+"” bosqichiga oʻtadi."
      :"“"+name+"” arizasi va uning bitimi amoCRMʼdan ham oʻchiriladi. Buni Oishadan qaytarib boʻlmaydi."),
    status,actions);
  dialog.addEventListener("close",()=>dialog.remove());
  document.body.append(dialog);
  dialog.showModal();
}
async function sendUnsorted(item,name,action){
  const request_id=crypto.randomUUID();
  await request("/unsorted/"+encodeURIComponent(item.uid),{method:"POST",
    body:JSON.stringify({request_id,action,confirmed:true})});
  await load();
  followUnsorted(request_id,name,15);
}
async function discardUnsorted(id){
  try{await request("/operations/"+id+"/discard",{method:"POST"});await load();}
  catch(e){error(e.message);}
}
// Natija odatda yarim daqiqada keladi. Tugagach doska yangilanadi va natija aytiladi.
function followUnsorted(id,name,left){
  if(left<=0)return;
  setTimeout(async()=>{
    let op;
    try{op=await request("/unsorted/operations/"+id);}
    catch(e){if([401,403].includes(e.status))return resetConsole();}
    if(!op || ["queued","sending"].includes(op.state) && op.reason!=="quiet_hours_deferred")
      return followUnsorted(id,name,left-1);
    if(!dragged)await load();
    const text="“"+name+"”. "+operationText(op);
    if(op.state==="applied")$("notice").textContent=text;else error(text);
  },4000);
}
