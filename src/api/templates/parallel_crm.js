"use strict";
const API = "/api/crm/parallel";
const $ = id => document.getElementById(id);
let data = null, selected = null, offset = 0, searchTimer, detailVersion = 0;
let pendingEdit = null;
const labels = {queued:"amoCRM’ga yuborish kutilmoqda",sending:"Yuborilmoqda",uncertain:"Natija noma’lum",
  conflict:"Tekshirish kerak",applied:"Tasdiqlandi",discarded:"Bekor qilindi"};
const reasons = {seller_changed:"Bitim sotuvchisi oʻzgargan. Kartani qayta tekshiring.",
  actor_access_changed:"Muallifning ruxsati tasdiqlanmadi. Oʻzgarish yuborilmadi.",
  actor_review_required:"Muallif ruxsatini va amoCRMʼdagi natijani tekshiring. Qayta yubormang.",
  remote_changed:"amoCRM’da bitim o‘zgargan",readback_mismatch:"Qayta tekshiruvda farq bor",
  remote_deleted:"amoCRM’da o‘chirilgan",ambiguous_write_review_required:"Natijani tekshirib, qayta tahrirlang",
  write_outcome_unknown:"Aloqa uzilgan, qayta tekshiriladi",interrupted_write:"Yuborish vaqtida tizim to‘xtagan",
  quiet_hours_deferred:"07:00 dan keyin yuboriladi",remote_read_unavailable:"amoCRM bilan aloqa kutilmoqda",
  unsorted_gone:"Bu ariza amoCRMʼda allaqachon koʻrib chiqilgan",
  task_not_allowed:"Yopiq yoki mijoz boʻlmagan bitimga vazifa qoʻyilmaydi",
  task_changed:"Vazifa amoCRMʼda oʻzgargan. Kartani qayta tekshiring.",
  task_closed:"Vazifa amoCRMʼda allaqachon yopilgan",
  task_missing:"Vazifa amoCRMʼda topilmadi",
  contact_changed:"Kontakt amoCRMʼda oʻzgargan. Kartani qayta tekshiring.",
  contact_missing:"Kontakt amoCRMʼda topilmadi yoki bu bitimdan uzilgan",
  contact_exists:"Bu raqam bilan kontakt allaqachon bor. Raqamni qayta qoʻshing, Oisha uni taklif qiladi.",
  contact_link_unclear:"Kontakt yaratilgan boʻlishi mumkin, bitimga ulangani tasdiqlanmadi. Raqamni qayta qoʻshing, Oisha uni topadi.",
  manual_review_required:"Yuborilgani nomaʼlum, amoCRMʼda tekshiring"};
function el(tag, text, cls) { const node = document.createElement(tag); if(text !== undefined)node.textContent=text; if(cls)node.className=cls;return node; }
function time(value) {return value ? new Date(value*1000).toLocaleString("uz-UZ", {timeZone:"Asia/Tashkent"}) : "Hali tekshirilmagan";}
function resetConsole(){
  clearChats();
  clearTaskLinks();
  boardVersion++;detailVersion++;clearSales();receiptVersion++;deliveryVersion++;intakeRevision++;clearTimeout(searchTimer);
  data=selected=pendingEdit=null;
  document.body.replaceChildren();
  location.replace(API+"/console");
}
async function request(path, options={}) {
  const response = await fetch(API+path, {cache:"no-store",credentials:"same-origin",...options,
    headers:{"Content-Type":"application/json","X-Oisha-CRM":"1",...options.headers}});
  if(path==="/phone-check" && response.status>=500 && response.headers?.get("X-Oisha-CRM-Reads")!=="blocked")return {matched:null};
  const body = await response.json().catch(()=>({}));
  if(!response.ok)throw Object.assign(new Error(typeof body.detail==="string" ? body.detail : "So‘rov bajarilmadi ("+response.status+")"),{status:response.status});
  return body;
}
function error(message) { $("error").hidden=!message; $("error").textContent=message || ""; }
function options(node, items, placeholder) {
  const previous=node.value;
  node.replaceChildren(...(placeholder?[new Option(placeholder,"")]:[]),...items.map(i=>new Option(i.name,String(i.id))));
  node.value=previous;
}
const SALES_PIPELINE="11162698";
const STAGE_NAMES={"Неразобранное":"Saralanmagan"};
function stageName(name){return STAGE_NAMES[name]||name;}
function pipelineChoices(list){
  return [...list].sort((a,b)=>(String(a.id)===SALES_PIPELINE?-1:String(b.id)===SALES_PIPELINE?1:0)
    ||(a.name.startsWith("[ARXIV]")-b.name.startsWith("[ARXIV]"))||(a.sort||0)-(b.sort||0));
}
function boardPipeline(){return $("pipeline").value||SALES_PIPELINE;}
function showIntakeReview(counts, gaps, overlaps, salesGaps, meta, older, oldest, unmapped, missing) {
  const banner=$("intake-review");
  const parts=[];
  if(counts===null)parts.push("Yangi mijozlar qabulini tekshirib boʻlmadi.");
  if(counts?.uncertain)parts.push("Natijasi nomaʼlum arizalar soni "+counts.uncertain+".");
  if(counts?.sending)parts.push("Kamida 15 daqiqadan beri javob kutilayotgan arizalar soni "+counts.sending+".");
  if(counts?.rejected)parts.push("Rad etilgan arizalar soni "+counts.rejected+".");
  if(counts?.missing_lead)parts.push("Qabul qilingan, ammo Oisha nusxasida bitimi topilmagan arizalar soni "+counts.missing_lead+".");
  if(counts?.invalid_link)parts.push("Bitim raqami tasdiqlanmagan arizalar soni "+counts.invalid_link+".");
  if(counts?.invalid_record)parts.push("Qabul jurnalida holati tushunarsiz yozuvlar soni "+counts.invalid_record+".");
  if(parts.length && counts)parts.push("Qayta yuborishdan avval amoCRMʼni tekshiring.");
  if(missing)parts.push(receiptCoverage(missing));
  else if(meta===null)parts.push("Meta arizalari holatini tekshirib boʻlmadi.");
  for(const [group,label] of [[meta,"Oxirgi 24 soatda yangilangan"],[older,"24 soatdan beri yangilanmagan"]]){
    if(!group)continue;
    const reasons=[];
    if(group.event_seen)reasons.push(group.event_seen+" tasining ariza raqami Oisha nusxasida uchradi");
    if(group.archive_review)reasons.push(group.archive_review+" tasining arxivdagi CRM tasdigʻi yetarli emas");
    if(group.claimed)reasons.push(group.claimed+" tasini qabul qilishga urinish qayd etilgan, natija nomaʼlum");
    if(group.phone_conflict)reasons.push(group.phone_conflict+" tasida turli telefon raqamlari berilgan");
    if(group.invalid_phone)reasons.push(group.invalid_phone+" tasida telefon raqamini tekshirish kerak");
    if(group.missing_phone)reasons.push(group.missing_phone+" tasida yaroqli telefon raqami topilmagan");
    if(group.conflict)reasons.push(group.conflict+" tasida turli bitimlar qayd etilgan");
    if(group.ambiguous)reasons.push(group.ambiguous+" tasida telefon bir nechta kontakt yoki bitimga tegishli");
    if(group.no_channel)reasons.push(group.no_channel+" tasida yaroqli aloqa maʼlumoti yoʻq");
    if(group.failed)reasons.push(group.failed+" tasining CRMga yozilgani tasdiqlanmadi");
    if(group.pending)reasons.push(group.pending+" tasi tasdiq kutmoqda");
    if(reasons.length)parts.push(label+" Meta arizalaridan "+reasons.join(", ")+".");
  }
  if(oldest)parts.push("Tasdiqlanmagan Meta arizalari boʻyicha eng eski qayd "+time(oldest)+".");
  if(overlaps===null)parts.push("Meta arizalarini tekshirib boʻlmadi.");
  if(overlaps>0)parts.push("Bir nechta bitimga bogʻlangan Meta arizalari soni "+overlaps+".");
  if(gaps===null)parts.push("Bitimlarga sotuvchi biriktirilganini tekshirib boʻlmadi.");
  if(gaps>0){
    parts.push("Barcha yoʻnalishlarda sotuvchisi aniq belgilanmagan ochiq bitimlar soni "+gaps+".");
    if(Number.isInteger(salesGaps))parts.push("Shundan sotuv boʻlimida "+salesGaps+" ta.");
  }
  if(unmapped===null)parts.push("Sotuvchilarni faol akkauntlar bilan solishtirib boʻlmadi.");
  if(unmapped>0)parts.push("Sotuvdagi yana "+unmapped+" ta ochiq bitimda sotuvchi koʻrsatilgan, ammo faol akkauntga mosligi tasdiqlanmadi.");
  banner.hidden=parts.length===0;
  banner.textContent=parts.join(" ");
}
let gapsOnly=false, requestedGaps=false, boardVersion=0, boardLoading=false;
$("sales-gaps").onclick=()=>{
  clearTimeout(searchTimer);
  offset=0;
  $("search").value=$("seller").value="";
  refreshBoard(!requestedGaps);
};
// Telefon raqami havolada qolmasin: qidiruv matni soʻrov tanasida yuboriladi.
function searchBody(){
  const q=$("search").value.trim();
  return q?{method:"POST",body:JSON.stringify({q})}:{};
}
async function load(review=requestedGaps) {
  requestedGaps=review;
  const version=++boardVersion;
  boardLoading=true;
  const watch=journalWatch();
  try {
    const next=await request("/snapshot?offset="+offset+watch.query+"&sales_gaps="+(review===true)+"&sales_access="+(review===true)+followupQuery(review)+(review===true?"":"&pipeline="+encodeURIComponent(boardPipeline())),searchBody());
    if(version!==boardVersion)return;
    if(data && (data.can_manage!==next.can_manage || data.seller_view!==next.seller_view))return resetConsole();
    if(gapsOnly!==(review===true))$("board").scrollLeft=0;
    gapsOnly=review===true;
    const toggle=$("sales-gaps");
    toggle.hidden=!gapsOnly && !(next.sales_assignment_gaps>0 || next.sales_unmapped>0);
    toggle.setAttribute("aria-pressed",String(gapsOnly));
    toggle.textContent=gapsOnly?"Sotuv doskasiga qaytish":"Mas’ulni tekshirish";
    $("seller").disabled=$("pipeline").disabled=gapsOnly;
    $("add-lead").hidden = !(next.writeback && next.can_write);
    data=next;
    showFollowup(next,gapsOnly);
    resetReceiptReview(next);
    showIntakeLinks(next);
    resetTaskLinks(next);
    resetSalesReport(next);
    showIntakeReview(next.intake_review, next.assignment_gaps, next.meta_id_overlaps, next.sales_assignment_gaps,
      next.meta_delivery_24h, next.meta_delivery_older, next.meta_delivery_oldest_at, next.sales_unmapped, next.meta_delivery_missing);
    options($("pipeline"),pipelineChoices(data.pipelines),"");
    if(!$("pipeline").value && data.pipelines.some(p=>String(p.id)===SALES_PIPELINE))$("pipeline").value=SALES_PIPELINE;
    const sellers=[...new Set([...data.leads.map(l=>l.seller),$("seller").value].filter(Boolean))].sort((a,b)=>a.localeCompare(b));
    options($("seller"),sellers.map(n=>({id:n,name:n})),"Barcha sotuvchilar");
    $("seller").parentElement.hidden=data.seller_view;
    $("sync").hidden=!data.can_manage;
    const status=data.sync.state;
    const messages={ready:"amoCRM bilan oxirgi tekshiruv: "+time(data.leads_checked_at),
      partial:data.sync.untrusted_scans?.length
        ? "Toʻliq tekshiruvda koʻp yozuv topilmadi. Ular saqlandi. Nusxada ortiqcha yozuvlar boʻlishi mumkin."
        : "Ma’lumotlar qismlab olinmoqda. Hozir yuklangan bitimlar ko‘rsatilgan.",
      never_synced:"Hali ma’lumot olinmagan. Sinxronlashni sozlash kerak.",
      unavailable:"Sinxronlash tugamadi. Bitimlar oxirgi marta tekshirilgan vaqt "+time(data.leads_checked_at)};
    $("notice").textContent=!data.enabled ? "Sinxronlash hali yoqilmagan. Ma’lumotlar joriy deb hisoblanmaydi." :
      (messages[status] || "Sinxronlash tekshirilmoqda.");
    if(!data.writeback)$("notice").textContent+=" Hozir ko‘rish rejimi.";
    $("notice").className=status==="ready" && data.enabled ? "" : "warn";
    if(data.enabled && status==="ready" && (!data.leads_fresh || !data.sync.checked_at || Date.now()/1000-data.sync.checked_at>180)){
      $("notice").textContent=data.leads_covered_until
        ? "Tekshiruv eskirgan yoki tugamagan. Bitimlar shu vaqtgacha tekshirilgan: "+time(data.leads_covered_until)
        : "Bitimlar qaysi vaqtgacha tekshirilgani nomaʼlum.";
      $("notice").className="warn";
    }
    updateEdit(watch);
    if(!data)return;
    $("prev").disabled=offset===0;
    $("next").disabled=offset+data.limit>=data.loaded_total;
    $("page").textContent=data.loaded_total ? (offset+1)+"–"+Math.min(offset+data.limit,data.loaded_total)+" / "+data.loaded_total : "Bitim yo‘q";
    const failed=settleMoves();
    renderBoard();renderOperations();error(failed);refreshMyTasks();return true;
  } catch(e) {
    if(version!==boardVersion)return;
    if(data && [401,403].includes(e.status))return resetConsole();
    if(selected && sameCard(watch) && pendingEdit && !pendingEdit.saving)lockEdit("Yangilash amalga oshmadi. Jurnalni tekshiring.");
    requestedGaps=gapsOnly;
    if(!data)$("board").replaceChildren();
    resetSalesReport({});
    resetTaskLinks();
    resetReceiptReview({});
    showIntakeLinks({});
    showIntakeReview(undefined);
    if(gapsOnly && data){
      data.followup=null;
      showFollowup(data,true);
      renderBoard();
    }
    error(data ? e.message+" Oxirgi muvaffaqiyatli koʻrinish saqlanib turibdi." : e.message);
    $("notice").textContent=data ? "Koʻrsatilgan maʼlumotlar eskirgan boʻlishi mumkin." : "Bitimlarni yuklab boʻlmadi.";
    $("notice").className="warn";
  } finally {
    if(version===boardVersion)boardLoading=false;
  }
}
$("edit").addEventListener("submit",async event=>{
  event.preventDefault();if(!selected || $("save").disabled || pendingEdit)return;
  let patch;
  try{patch=cardPatch();}catch(e){$("edit-status").textContent=e.message;return;}
  await sendEdit(patch);
});
$("stage").onchange=paintStage;
$("edit-reset").onclick=resetCard;
$("detail").addEventListener("close",()=>{detailVersion++;clearChats();selected=pendingEdit=null;refreshMyTasks();});
$("close").onclick=()=>$("detail").close();
$("pipeline").onchange=()=>{clearTimeout(searchTimer);$("search").value="";offset=0;$("board").scrollLeft=0;refreshBoard();};
$("seller").onchange=()=>{$("board").scrollLeft=0;renderBoard();};
$("show-empty").onchange=renderBoard;
$("list-toggle").onclick=toggleList;
$("search").oninput=()=>{clearTimeout(searchTimer);searchTimer=setTimeout(()=>{offset=0;$("board").scrollLeft=0;refreshBoard();},300);};
$("prev").onclick=()=>{offset=Math.max(0,offset-data.limit);refreshBoard();};
$("next").onclick=()=>{offset+=data.limit;refreshBoard();};
$("sync").onclick=async()=>{ $("sync").disabled=true;try{await request("/sync",{method:"POST"});
  $("notice").textContent="Yangilash so‘raldi. Natija keyingi tekshiruvda ko‘rinadi.";
}catch(e){error(e.message);}finally{$("sync").disabled=false;}};
$("add-lead").onclick=()=>{resetCheck();$("intake").showModal();};
$("cancel-intake").onclick=()=>$("intake").close();
function clearOverlaps(){
  $("overlap-groups").replaceChildren();
  $("overlap-result").textContent="";
}
$("overlap-review").ontoggle=clearOverlaps;
function matchLabel(id,result){
  const pipelineId=result.pipeline_ids?.[id];
  const name=data?.pipelines?.find(p=>p.id===pipelineId)?.name;
  return (name ? name+" / " : "")+"Bitim #"+id;
}
$("check-overlaps").onclick=async()=>{
  const button=$("check-overlaps");
  button.disabled=true;
  clearOverlaps();
  $("overlap-result").textContent="Tekshirilmoqda…";
  try{
    const result=await request("/overlaps");
    if(!$("overlap-review").open)return;
    $("overlap-result").textContent="Bir nechta kontaktdagi raqamlar soni "+result.shared_numbers+
      ". Bir nechta ochiq bitimdagi raqamlar soni "+result.groups.length+".";
    for(const [index,ids] of result.groups.entries()){
      const row=el("p","Raqam "+(index+1)+" ");
      const common=result.common_contact?.[index];
      if(typeof common==="boolean"){
        row.append(el("span",common ? "Barcha bitimlarda umumiy kontakt bor. "
          : "Bu raqam uchun barcha bitimlarga umumiy kontakt yoʻq. "));
      }
      for(const id of ids){
        const link=el("button",matchLabel(id,result));
        link.type="button";
        link.onclick=()=>openLead(id);
        row.append(link);
      }
      $("overlap-groups").append(row);
    }
  }catch(e){$("overlap-result").textContent=e.message;}
  finally{button.disabled=false;}
};
let intakeRevision=0;
function resetCheck(){
  intakeRevision++;
  $("intake-status").replaceChildren();
}
$("intake-form").oninput=resetCheck;
$("intake").onclose=resetCheck;
function showMatches(check,body,revision){
  const status=$("intake-status");
  status.textContent=check.warning ? check.warning+" " : check.matched===null
    ? "Raqamni toʻliq tekshirib boʻlmadi. "
    : "Bu raqam CRMʼda bor. Ochiq bitimlar soni "+check.open+". ";
  for(const id of check.lead_ids || []){
    const link=el("button",matchLabel(id,check)+" ni ochish");
    link.type="button";
    link.onclick=async()=>{
      $("intake").close();
      await openLead(id);
    };
    status.append(link);
  }
  const extra=el("button","Alohida kontakt va yangi bitim ochish");
  extra.type="button";
  extra.onclick=()=>submitLead(body,revision,true);
  status.append(extra);
}

async function submitLead(body,revision,confirmed){
  const save=$("submit-intake"), name=$("lead-name"), phone=$("lead-phone");
  if(save.disabled || revision!==intakeRevision || !$("intake").open)return;
  save.disabled=true;
  $("intake-status").textContent="Tekshirilmoqda…";
  try{
    if(!confirmed){
      const check=await request("/phone-check",{method:"POST",body:JSON.stringify(body)});
      if(revision!==intakeRevision || !$("intake").open)return;
      if(check.matched!==false){
        showMatches(check,body,revision);
        return;
      }
    }
    $("intake-status").textContent="Saqlanmoqda…";
    name.readOnly=phone.readOnly=true;
    const result=await request("/leads",{method:"POST",body:JSON.stringify({...body,confirm_separate:confirmed})});
    if(revision!==intakeRevision || !$("intake").open)return;
    if(result?.ok!==true || !Number.isSafeInteger(result.lead_id) || result.lead_id<=0){
      $("intake-status").textContent="Bitim tasdiqlanmadi. Qayta yubormang. Natijani tekshiring.";
      return;
    }
    $("intake-form").reset();$("intake-status").textContent="";$("intake").close();
    offset=0;$("search").value="";
    if(!await load(false) || $("intake").open)return;
    const visible=data?.leads.some(lead=>lead.id===result.lead_id);
    const message=visible?"Mijoz saqlandi. Bitim #"+result.lead_id:"Mijoz saqlandi.";
    $("notice").textContent=message+(result.note_saved===true?"":" Izoh yozilgani tasdiqlanmadi.");
  }catch(e){
    if(revision!==intakeRevision || !$("intake").open)return;
    if([401,403].includes(e.status))return resetConsole();
    $("intake-status").textContent=e.status?e.message:"Natija nomaʼlum. Qayta yubormang. Bitimni tekshiring.";
  }
  finally{
    name.readOnly=phone.readOnly=false;
    save.disabled=false;
  }
}
$("intake-form").onsubmit=event=>{
  event.preventDefault();
  const body={name:$("lead-name").value,phone:$("lead-phone").value};
  return submitLead(body,intakeRevision,false);
};
function refreshBoard(review=requestedGaps){
  load(review).catch(()=>error("Bitimlarni yangilab boʻlmadi."));
}
refreshBoard();
setInterval(()=>{if(!document.hidden && !boardLoading && !dragged)refreshBoard();},60000);
