"use strict";
// Bitim kartasi: chapda maydonlar, oʻngda tarix va yozish joyi.
function phones(contact) {return (contact.custom_fields_values || []).filter(f=>f.field_code==="PHONE")
  .flatMap(f=>f.values || []).map(v=>v.value).filter(Boolean);}
function fieldRow(f) {const row=el("div",undefined,"field-row");row.append(el("span",f.name,"field-name"),el("span",f.value,"field-value"));return row;}
function renderFields(fields) {
  const root=$("fields");root.replaceChildren(...fields.main.map(fieldRow));
  if(!fields.main.length)root.append(el("p","Qoʻshimcha maʼlumot kiritilmagan.","subtle"));
  if(fields.tracking.length){
    const more=el("details",undefined,"tracking");more.append(el("summary","Reklama izlari ("+fields.tracking.length+")"),...fields.tracking.map(fieldRow));
    root.append(more);
  }
}
const noteKinds={sms_in:"Kiruvchi SMS",sms_out:"Chiquvchi SMS",attachment:"Fayl biriktirilgan",
  service_message:"Tizim xabari",extended_service_message:"Tizim xabari",geolocation:"Joylashuv"};
function duration(sec){if(!Number.isFinite(sec))return "davomiyligi nomaʼlum";
  const m=Math.floor(sec/60),s=sec%60;return (m?m+" daq ":"")+s+" s";}
function noteText(n){
  if(n.call){const head="Qoʻngʻiroq ("+(n.call.direction==="in"?"kiruvchi":"chiquvchi")+"), "+duration(n.call.duration);
    return n.text?head+"\n"+n.text:head;}
  return n.text || noteKinds[n.type] || "Hodisa";
}
function feedItem(kind,when,text){
  const row=el("article",undefined,"feed-item feed-"+kind);
  row.append(el("span",when,"feed-time"),el("p",text,"feed-text"));
  return row;
}
function scrollFeed(){const feed=$("feed");feed.scrollTop=feed.scrollHeight;}
function renderTasks(result){
  const root=$("tasks"), open=result.tasks.filter(t=>!t.is_completed), now=Date.now()/1000;
  root.replaceChildren(...open.map(t=>feedItem(t.complete_till<now?"late":"task","Muddat: "+time(t.complete_till),t.text)));
  if(result.tasks_total>result.tasks.length)root.append(el("p",result.tasks.length+" / "+result.tasks_total+" ta vazifa ko‘rsatilgan. Qolgan tarix amoCRM’da.","subtle"));
  if(!open.length)root.append(el("p","Ochiq vazifa yoʻq.","subtle"));
}
function renderContacts(result){
  const root=$("contacts");root.replaceChildren();
  for(const c of result.contacts){
    const row=el("div",undefined,"contact");
    row.append(el("strong",c.name || "Kontakt #"+c.id));
    const numbers=phones(c);
    row.append(...(numbers.length?numbers.map(n=>fieldRow({name:"Telefon",value:n})):[el("p","Telefon kiritilmagan","subtle")]));
    root.append(row);
  }
  for(const co of result.companies || [])root.append(el("div","Kompaniya: "+(co.name || "#"+co.id),"contact"));
  if(!result.contacts.length && !(result.companies || []).length)root.append(el("p","Kontakt ma’lumoti hali yuklanmagan.","subtle"));
}
function paintStage(){
  const pipeline=data.pipelines.find(p=>p.id===selected?.pipeline_id);
  const color=pipeline?._embedded?.statuses?.find(s=>String(s.id)===$("stage").value)?.color;
  $("stage-line").style.backgroundColor=/^#[0-9a-f]{6}$/i.test(color||"")?color:"";
}
function fillCard(id,result){
  $("lead-id").textContent="#"+id;$("name").value=selected.name;
  $("lead-tags").replaceChildren(...(selected._embedded?.tags || []).map(t=>el("span",t.name,"tag")));
  $("owner").replaceChildren(...data.users.map(u=>new Option(u.name,String(u.id))));
  $("owner").value=String(selected.responsible_user_id);
  $("price").value=priceInput(selected.price);$("price-currency").textContent=currency();
  const pipeline=data.pipelines.find(p=>p.id===selected.pipeline_id);
  $("lead-funnel").textContent=pipeline?.name || "";
  $("stage").replaceChildren(...(pipeline?._embedded?.statuses || []).map(s=>new Option(stageName(s.name),String(s.id))));
  $("stage").value=String(selected.status_id);
  paintStage();
  renderFields(result.fields || {main:[],tracking:[]});
  renderContacts(result);renderTasks(result);
  // The configured account URL is supplied by the backend; never infer a subdomain.
  $("source").hidden=!data.source_url;
  if(data.source_url)$("source").href=data.source_url+"/leads/detail/"+id;
}
async function loadNotes(id,version,tasks){
  $("notes").replaceChildren(el("p","Tarix yuklanmoqda…","subtle"));
  try {
    const {notes}=await request("/leads/"+id+"/notes");
    if(version!==detailVersion)return;
    // amoCRM tartibi: eskisi yuqorida, yangisi pastda.
    const items=[...notes.map(n=>({at:n.created_at||0,row:feedItem(n.call?"call":"note",time(n.created_at),noteText(n))})),
      ...tasks.filter(t=>t.is_completed).map(t=>({at:t.updated_at||0,row:feedItem("done",time(t.updated_at),t.text+(t.result?.text?"\n"+t.result.text:""))}))];
    $("notes").replaceChildren(...items.sort((a,b)=>a.at-b.at).map(i=>i.row));
    if(!items.length)$("notes").append(el("p","So‘nggi izohlar yo‘q.","subtle"));
  }catch(e){if(version===detailVersion)$("notes").replaceChildren(el("p",e.message,"subtle"));}
  if(version===detailVersion)scrollFeed();
}
async function openLead(id,message) {
  const version=++detailVersion;
  try {
    const result=await request("/leads/"+id);
    if(version!==detailVersion)return;
    selected=result.lead;pendingEdit=null;
    fillCard(id,result);
    startEdit(result);
    if(message && !pendingEdit)$("edit-status").textContent=message;
    if(!$("detail").open)$("detail").showModal();
    await loadNotes(id,version,result.tasks);
  }catch(e){
    if(version!==detailVersion)return;
    if($("detail").open)$("edit-status").textContent=e.message;
    error(e.message);
  }
}
function priceInput(value){return value===null || value===undefined ? "" : String(value).replace(/\B(?=(\d{3})+$)/g," ");}
function readPrice(){
  // Brauzer tiliga bogʻliq emas: "1500000", "1 500 000" va "1,500,000" bir xil, "1,5" esa rad etiladi.
  const text=String($("price").value).trim().replace(/\s/g," ");
  if(text==="")return selected.price?0:selected.price;
  return /^(\d{1,12}|\d{1,3}([ ,]\d{3}){1,3})$/.test(text)?Number(text.replace(/[ ,]/g,"")):NaN;
}
function cardPatch(){
  const patch={}, price=readPrice();
  if($("name").value!==selected.name)patch.name=$("name").value;
  if(Number($("stage").value)!==selected.status_id)patch.status_id=Number($("stage").value);
  if(!$("owner").disabled && $("owner").value && Number($("owner").value)!==selected.responsible_user_id)
    patch.responsible_user_id=Number($("owner").value);
  if(Number.isNaN(price))throw Error("Byudjetga faqat butun son yozing.");
  if(price!==selected.price)patch.price=price;
  const text=$("activity-text").value.trim(), due=$("due").value;
  if(due&&!text)throw Error("Vazifa matnini kiriting.");
  if(text){
    if(Object.keys(patch).length)throw Error("Bitim va izohni alohida saqlang.");
    if(due)patch.task={text,complete_till:Math.floor(new Date(due).getTime()/1000)};
    else patch.note=text;
  }
  if(!Object.keys(patch).length)throw Error("O‘zgarish kiritilmadi.");
  return patch;
}
