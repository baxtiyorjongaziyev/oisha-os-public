"use strict";
let journalOffset=0;

function journalWatch(){
  const id=selected?.id, key=pendingEdit?.request_id;
  return {id, key, version:detailVersion,
    query:"&journal_offset="+journalOffset+(id?"&focus_id="+id:"")+
      (id&&key?"&tracked="+encodeURIComponent(key):"")};
}
function sameCard(watch){
  return watch.version===detailVersion && selected?.id===watch.id && pendingEdit?.request_id===watch.key;
}
function activeOp(id){
  return (data.active_operations || data.operations).find(op=>op.lead_id===id &&
    ["queued","sending","uncertain","conflict"].includes(op.state));
}
const matchesInAmo={
  lead_verified_after_send:"Bitim oʻzgarishi yuborildi va amoCRMʼda tekshirildi.",
  unsorted_accept_verified:"Ariza qabul qilindi va amoCRMʼda tekshirildi.",
  unsorted_decline_verified:"Ariza rad etildi va amoCRMʼda tekshirildi.",
  contact_verified_after_send:"Kontakt oʻzgarishi yuborildi va amoCRMʼda tekshirildi.",
  note_verified_after_send:"Izoh yuborildi va amoCRMʼda tekshirildi.",
  task_verified_after_send:"Vazifa amoCRMʼga yuborildi va tekshirildi.",
  matched_before_send:"Maʼlumot avvaldan mos edi. Oʻzgarish yuborilmadi.",
  matched_after_uncertain:"Maʼlumot mos keldi. Oisha orqali yuborilgani tasdiqlanmadi.",
  verified_by_readback:"Maʼlumot mos keldi. Oisha orqali yuborilgani nomaʼlum."
};
function operationText(op){
  if(op.state==="applied"){
    return Object.hasOwn(matchesInAmo,op.reason)?matchesInAmo[op.reason]:"Amal yakunlangan. Yuborilgani nomaʼlum.";
  }
  const reason=reasons[op.reason];
  return (labels[op.state] || op.state)+(reason?" — "+reason:"");
}
// Faqat shu sabablarda amoCRMʼga hech narsa yuborilmagani aniq.
const notWritten=["remote_changed","task_not_allowed","actor_access_changed","contact_changed","contact_missing","contact_exists"];
function nextStep(op){
  if(op.state==="queued")return "Hali amoCRMʼga yozilmagan. Sizdan hech narsa talab qilinmaydi.";
  if(op.state==="sending" || op.state==="uncertain")return "amoCRMʼga yozilgani hali tasdiqlanmagan. Oisha oʻzi tekshiradi.";
  if(op.state!=="conflict")return "";
  if(!data.can_write)return "Buni rahbar hal qiladi.";
  return (notWritten.includes(op.reason)?"Oʻzgarish amoCRMʼga yozilmagan. ":"Avval bitimni amoCRMʼda ochib solishtiring. ")+
    "Keyin “Oʻzgarishni bekor qilib, davom etish” tugmasini bosing.";
}
function cardText(op){
  const text=operationText(op), step=nextStep(op);
  return step?text.replace(/[.]$/,"")+". "+step:text;
}
let blockedOp=null, editRefused="";
function lockEdit(message,op){
  $("name").readOnly=$("price").readOnly=true;
  $("save").disabled=$("activity-save").disabled=$("stage").disabled=$("owner").disabled=true;
  $("activity-text").readOnly=$("due").readOnly=true;
  lockFields(true);
  $("edit-status").textContent=message;
  blockedOp=op?.state==="conflict"?op.id:null;
  $("edit-reset").hidden=!!pendingEdit?.saving;
  $("edit-reset").textContent=blockedOp?"Oʻzgarishni bekor qilib, davom etish":"Kartani yangilash";
}
async function resetCard(){
  const id=selected?.id, operation=blockedOp;
  if(!id)return;
  $("edit-reset").disabled=true;
  try{
    if(operation)await request("/operations/"+operation+"/discard",{method:"POST"});
    if(selected?.id===id)await openLead(id);
    await load();
  }catch(e){if(selected?.id===id)$("edit-status").textContent=e.message;}
  finally{$("edit-reset").disabled=false;}
}
// Natija odatda 15 soniyada keladi. Bir daqiqalik umumiy yangilanish kutilmaydi.
function followEdit(key,left=10){
  if(!left)return;
  setTimeout(async()=>{
    if(pendingEdit?.request_id!==key)return;
    await load();
    if(pendingEdit?.request_id===key && !blockedOp)followEdit(key,left-1);
  },4000);
}
function startEdit(result){
  const active="active_operation" in result ? result.active_operation : activeOp(selected.id);
  const editable=data.writeback && data.can_write && !active && !result.edit_block && !selected.is_deleted;
  $("activity-text").value=$("due").value="";
  $("activity-text").readOnly=$("due").readOnly=!editable;
  $("activity").hidden=!editable;
  $("owner").disabled=!editable||!data.can_manage;
  $("name").readOnly=$("price").readOnly=$("stage").disabled=$("save").disabled=$("activity-save").disabled=!editable;
  lockFields(!editable);
  $("edit-reset").hidden=true;blockedOp=null;editRefused="";
  if(active){
    pendingEdit={request_id:active.id};
    lockEdit(cardText(active),active);
    return;
  }
  if(result.edit_block){lockEdit(result.edit_block);return;}
  $("edit-status").textContent=editable?
    "Saqlash amoCRMʼdagi shu bitimni ham oʻzgartiradi.":"Hozir koʻrish rejimi.";
}
function updateEdit(watch){
  if(!watch.id || !sameCard(watch))return;
  if(data.focus_visible===false){resetConsole();return;}
  const active=activeOp(watch.id);
  if(watch.key){
    const op=data.tracked_operation;
    if(active && active.id!==watch.key && !pendingEdit.saving){
      const previous=op?.id===watch.key && op.lead_id===watch.id ? operationText(op)+". " : "";
      pendingEdit={request_id:active.id};
      lockEdit(previous+"Joriy oʻzgarish — "+cardText(active),active);
    }else if(op && op.id===watch.key && op.lead_id===watch.id){
      lockEdit(cardText(op),op);
      if(["applied","discarded"].includes(op.state))openLead(watch.id,operationText(op));
    }else if(!pendingEdit.saving){
      lockEdit("Oʻzgarish holatini aniqlab boʻlmadi. Jurnalni tekshiring.");
    }
  }else if(active){
    pendingEdit={request_id:active.id};
    lockEdit((editRefused?editRefused+" ":"")+cardText(active),active);
  }else if(!data.writeback || !data.can_write){
    lockEdit("Hozir koʻrish rejimi.");
  }
}
async function sendEdit(patch){
  pendingEdit={request_id:crypto.randomUUID(),saving:true};
  const watch=journalWatch();
  lockEdit("Oʻzgarish saqlanmoqda…");
  try{
    const op=await request("/leads/"+watch.id,{method:"PATCH",body:JSON.stringify({
      request_id:watch.key,revision:selected.revision,patch})});
    if(!sameCard(watch))return;
    pendingEdit.saving=false;
    lockEdit(cardText(op),op);
    followEdit(watch.key);
    await load();
  }catch(e){
    if(!sameCard(watch))return;
    pendingEdit.saving=false;
    if([401,403].includes(e.status))return resetConsole();
    // Server aniq rad etgan: keyingi yangilanish bu sababni oʻchirmasin.
    if(e.status>=400 && e.status<500){pendingEdit=null;editRefused=e.message;}
    lockEdit(e.message);
  }
}
function deliverySummary(stats){
  if(!stats)return [];
  const lines=[];
  if(stats.sent){
    lines.push("Oisha yuborgan va qayta tekshirgan "+stats.sent+" ta oʻzgarish ("+
      stats.leads+" ta bitim tahriri, "+stats.notes+" ta izoh, "+stats.tasks+" ta vazifa)."+
      " Oxirgi tasdiq "+time(stats.last_sent)+".");
  }else{
    lines.push("Oisha yuborgan va qayta tekshirgan oʻzgarish hali yoʻq.");
  }
  if(stats.already_matched)lines.push(stats.already_matched+" ta oʻzgarish avvaldan mos edi.");
  if(stats.recovered)lines.push(stats.recovered+" ta oʻzgarishda yuborish natijasi noaniq. Keyingi tekshiruvda maʼlumot mos keldi.");
  if(stats.legacy)lines.push(stats.legacy+" ta eski yozuvda faqat maʼlumot mosligi tasdiqlangan.");
  return lines;
}
function journalSummary(page){
  const root=$("journal-summary"), pager=$("journal-nav");
  root.textContent="";
  pager.hidden=true;
  if(!page)return;
  journalOffset=page.offset;
  const lines=["Jami "+page.total+" ta. Navbatda "+(page.active-page.review)+
    " ta. Tekshirish kerak boʻlganlari "+page.review+" ta."];
  if(page.delivery && page.total){
    lines.push(...deliverySummary(page.delivery));
  }else if(page.verified){
    lines.push("amoCRM bilan mosligi tasdiqlangan oʻzgarishlar soni "+page.verified+" ta. Oxirgisi "+time(page.last_verified)+".");
  }else if(page.total){
    lines.push("Hali amoCRM bilan mosligi tasdiqlangan oʻzgarish yoʻq.");
  }
  root.textContent=lines.join(" ");
  if(page.total<=page.limit)return;
  pager.hidden=false;
  $("journal-page").textContent=(page.offset+1)+"–"+Math.min(page.total,page.offset+page.limit)+" / "+page.total;
  for(const [button,step] of [["journal-prev",-1],["journal-next",1]]){
    const target=page.offset+step*page.limit;
    $(button).disabled=target<0 || target>=page.total;
    $(button).onclick=()=>{
      journalOffset=target;
      refreshBoard();
    };
  }
}
function renderOperations(){
  journalSummary(data.operation_page);
  const root=$("operations");root.replaceChildren();
  if(!data.operations.length){root.append(el("p","Hozircha oʻzgarish yoʻq.","subtle"));return;}
  for(const op of data.operations){
    const row=el("div",undefined,"op"),link=el("button","#"+op.lead_id);
    link.onclick=()=>openLead(op.lead_id);row.append(link,el("span",time(op.changed_at),"subtle"));
    row.append(el("span",operationText(op),"op-state "+(op.state==="applied"?"op-ok":"op-error")));
    if(data.can_write && ["queued","conflict","uncertain"].includes(op.state)){
      const b=el("button","Bekor qilish");b.onclick=async()=>{b.disabled=true;try{
        await request("/operations/"+op.id+"/discard",{method:"POST"});await load();
      }catch(e){error(e.message);}finally{b.disabled=false;}};row.append(b);
    }
    root.append(row);
  }
}
