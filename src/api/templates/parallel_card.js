"use strict";
// Bitim kartasi: chapda maydonlar, oʻngda tarix va yozish joyi.
function phones(contact) {return (contact.custom_fields_values || []).filter(f=>f.field_code==="PHONE")
  .flatMap(f=>f.values || []).map(v=>v.value).filter(Boolean);}
function fieldRow(f) {const row=el("div",undefined,"field-row");row.append(el("span",f.name,"field-name"),el("span",f.value,"field-value"));return row;}
// Tahrirlanadigan maydonlar: har biri oʻz qiymatini oʻqiydi, faqat oʻzgargani yuboriladi.
let fieldInputs=[];
function plainInput(tag,value,limit){const node=el(tag);node.value=value;node.placeholder="…";if(limit)node.maxLength=limit;return node;}
function choiceBoxes(edit){
  const box=el("details",undefined,"multi"),head=el("summary"),current=edit.current || [];
  const boxes=edit.options.map(o=>{const node=el("input");node.type="checkbox";node.checked=current.includes(o.id);return {node,o};});
  const paint=()=>{head.textContent=boxes.filter(b=>b.node.checked).map(b=>b.o.name).join(", ") || "—";};
  box.append(head,...boxes.map(b=>{const label=el("label");b.node.onchange=paint;label.append(b.node,el("span",b.o.name));return label;}));
  paint();
  return {view:box,nodes:boxes.map(b=>b.node),read:()=>{
    const ids=boxes.filter(b=>b.node.checked).map(b=>b.o.id).sort((a,b)=>a-b);return ids.length?ids:null;}};
}
function readNumber(node,name){
  const text=node.value.replace(/\s/g,"");
  if(text && !/^\d{1,15}(\.\d{1,2})?$/.test(text))throw Error("“"+name+"” maydoniga faqat son yozing.");
  return text || null;
}
function fieldEditor(f){
  const edit=f.edit, text=edit.current ?? "";
  if(edit.type==="multiselect")return choiceBoxes(edit);
  if(edit.type==="select"){
    const node=el("select");
    node.replaceChildren(new Option("—",""),...edit.options.map(o=>new Option(o.name,String(o.id))));
    node.value=String(text);
    return {view:node,nodes:[node],read:()=>node.value?Number(node.value):null};
  }
  if(edit.type==="checkbox"){
    const node=el("input");node.type="checkbox";node.checked=edit.current===true;
    return {view:node,nodes:[node],read:()=>node.checked || null};
  }
  if(edit.type==="numeric"){
    const node=plainInput("input",/^\d+$/.test(text)?priceInput(text):text,24);node.inputMode="decimal";
    return {view:node,nodes:[node],read:()=>readNumber(node,f.name)};
  }
  if(edit.type==="date"){
    const node=el("input");node.type="date";node.value=text;
    // Chala yozilgan sana boʻsh koʻrinadi: uni “tozalash” deb yubormaymiz.
    return {view:node,nodes:[node],read:()=>{
      if(node.validity?.badInput)throw Error("“"+f.name+"” sanasini toʻliq kiriting.");
      return node.value || null;}};
  }
  const node=edit.type==="textarea"?plainInput("textarea",text,5000):plainInput("input",text,256);
  if(edit.type==="textarea")node.rows=text.length>60?4:2;
  return {view:node,nodes:[node],read:()=>node.value.trim() || null};
}
function rawValue(nodes){return JSON.stringify(nodes.map(n=>n.type==="checkbox"?!!n.checked:String(n.value)));}
function editableRow(f){
  const editor=fieldEditor(f), row=el(f.edit.type==="multiselect"?"div":"label",undefined,"field-row");
  row.append(el("span",f.name,"field-name"),editor.view);
  fieldInputs.push({id:f.id,initial:rawValue(editor.nodes),...editor});
  return row;
}
function lockFields(locked){lockTasks(locked);for(const f of fieldInputs)for(const node of f.nodes)node.disabled=locked;}
function changedFields(){
  const changes={};
  for(const f of fieldInputs)if(rawValue(f.nodes)!==f.initial)changes[f.id]=f.read();
  return changes;
}
function renderFields(fields) {
  fieldInputs=[];
  const root=$("fields");root.replaceChildren(...fields.main.map(f=>f.edit?editableRow(f):fieldRow(f)));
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
  resetTaskCards();
  const root=$("tasks"), open=result.tasks.filter(t=>!t.is_completed), now=Date.now()/1000;
  root.replaceChildren(...open.map(t=>taskCard(t,feedItem(t.complete_till<now?"late":"task","Muddat: "+time(t.complete_till),t.text))));
  if(result.tasks_total>result.tasks.length)root.append(el("p",result.tasks.length+" / "+result.tasks_total+" ta vazifa ko‘rsatilgan. Qolgan tarix amoCRM’da.","subtle"));
  if(!open.length)root.append(el("p","Ochiq vazifa yoʻq.","subtle"));
}
function phoneRow(number){
  const row=fieldRow({name:"Telefon",value:""}), dial=String(number).replace(/[^\d+]/g,"");
  if(!dial)return fieldRow({name:"Telefon",value:number});
  const link=el("a",number);link.href="tel:"+dial;row.lastChild.append(link);
  return row;
}
function renderContacts(result){
  const root=$("contacts");root.replaceChildren();
  for(const c of result.contacts){
    const row=el("div",undefined,"contact");
    row.append(el("strong",c.name || "Kontakt #"+c.id));
    const numbers=phones(c);
    row.append(...(numbers.length?numbers.map(phoneRow):[el("p","Telefon kiritilmagan","subtle")]));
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
    const [{notes},{calls,problem}]=await Promise.all([request("/leads/"+id+"/notes"),contactCalls(id)]);
    if(version!==detailVersion)return;
    // amoCRM tartibi: eskisi yuqorida, yangisi pastda.
    const noteRow=n=>{const row=feedItem(n.call?"call":"note",time(n.created_at),noteText(n));if(n.call)row.append(callPlayer(id,n));return row;};
    const items=[...notes,...calls].map(n=>({at:n.created_at||0,row:noteRow(n)})).concat(
      tasks.filter(t=>t.is_completed).map(t=>({at:t.updated_at||0,row:feedItem("done",time(t.updated_at),t.text+(t.result?.text?"\n"+t.result.text:""))})));
    $("notes").replaceChildren(...items.sort((a,b)=>a.at-b.at).map(i=>i.row));
    if(!items.length)$("notes").append(el("p","So‘nggi izohlar yo‘q.","subtle"));
    if(problem)$("notes").append(el("p",problem,"subtle"));
  }catch(e){if(version===detailVersion)$("notes").replaceChildren(el("p",e.message,"subtle"));}
  if(version===detailVersion)scrollFeed();
}
async function openLead(id,message) {
  const version=++detailVersion;
  clearChats();
  try {
    const result=await request("/leads/"+id);
    if(version!==detailVersion)return;
    selected=result.lead;pendingEdit=null;
    fillCard(id,result);
    startEdit(result);
    if(message && !pendingEdit)$("edit-status").textContent=message;
    if(!$("detail").open)$("detail").showModal();
    await Promise.all([loadChats(id,version),loadNotes(id,version,result.tasks)]);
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
const NOTHING_CHANGED="O‘zgarish kiritilmadi.";
function cardPatch(){
  const patch={}, price=readPrice();
  if($("name").value!==selected.name)patch.name=$("name").value;
  if(Number($("stage").value)!==selected.status_id)patch.status_id=Number($("stage").value);
  if(!$("owner").disabled && $("owner").value && Number($("owner").value)!==selected.responsible_user_id)
    patch.responsible_user_id=Number($("owner").value);
  if(Number.isNaN(price))throw Error("Byudjetga faqat butun son yozing.");
  if(price!==selected.price)patch.price=price;
  const fields=changedFields();
  if(Object.keys(fields).length)patch.custom_fields=fields;
  const text=$("activity-text").value.trim(), due=$("due").value;
  if(due&&!text)throw Error("Vazifa matnini kiriting.");
  if(text){
    if(Object.keys(patch).length)throw Error("Bitim va izohni alohida saqlang.");
    if(due)patch.task={text,complete_till:Math.floor(new Date(due).getTime()/1000)};
    else patch.note=text;
  }
  if(!Object.keys(patch).length)throw Error(NOTHING_CHANGED);
  return patch;
}
