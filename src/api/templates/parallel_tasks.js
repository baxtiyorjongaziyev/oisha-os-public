"use strict";
let taskLinkVersion=0, taskLinkOffset=0;
const taskLinkCategories={
  all:"Barchasi",contacts:"Kontakt",closed:"Yopilgan bitim",companies:"Kompaniya",
  missing:"Bogʻlangan yozuv topilmadi",unlinked:"Biriktirilmagan",
  invalid:"Bogʻlanish noaniq",unknown:"Bajarilgani nomaʼlum"
};

function clearTaskLinks(){
  taskLinkVersion++;
  $("task-link-status").textContent="";
  $("task-link-list").replaceChildren();
  $("task-link-nav").hidden=true;
  $("task-link-page").textContent="";
  $("task-link-category").replaceChildren(new Option("Barchasi","all"));
}
function resetTaskLinks(snapshot){
  const box=$("task-links");
  box.hidden=snapshot?.can_review_tasks!==true;
  if(box.hidden){
    clearTaskLinks();
    box.open=false;
  }else if(box.open){
    refreshTaskLinks(taskLinkOffset);
  }
}
function taskLinkRow(item){
  const row=el("li");
  const label=taskLinkCategories[item.category]+(item.parent_id?" #"+item.parent_id:"");
  const target=el(item.category==="closed"?"button":"span",label);
  if(item.category==="closed"){
    target.type="button";
    target.onclick=()=>openLead(item.parent_id);
  }
  if(item.category==="contacts" && item.related_lead){
    const show=el("button","Kontakt koʻrsatilgan bitim #"+item.related_lead);
    show.type="button";
    show.onclick=()=>openLead(item.related_lead);
    target.append(el("br"),show);
  }else if(item.category==="contacts" && item.related_count>1){
    target.append(el("br"),el("span",item.related_count+" ta ochiq bitimga bogʻlangan.","subtle"));
  }
  const due=item.category==="unknown"?"Avval vazifa holatini tekshiring.":
    item.due===null?"Muddati nomaʼlum":(item.late?"Kechikkan · ":"Muddat · ")+time(item.due);
  row.append(el("strong","Vazifa #"+item.id),target,el("span",due,item.late?"late":"subtle"));
  return row;
}
function renderTaskLinks(result){
  taskLinkOffset=result.offset;
  const select=$("task-link-category");
  const all=Object.values(result.counts).reduce((n,value)=>n+value,0);
  select.replaceChildren(...Object.entries(taskLinkCategories).map(([key,label])=>
    new Option(label+" ("+(key==="all"?all:result.counts[key])+")",key)));
  select.value=result.category;
  const text=["Tanlangan guruhda "+result.total+" ta qayd."];
  if(result.total){
    if(result.category!=="unknown"){
      text.push(result.overdue+" ta vazifa kechikkan.");
      if(result.no_deadline)text.push(result.no_deadline+" ta vazifaning muddati nomaʼlum.");
    }
    if(["all","unknown"].includes(result.category) && result.counts.unknown){
      text.push(result.counts.unknown+" ta vazifaning bajarilgani nomaʼlum. Ular kechikkanlar hisobiga kirmaydi.");
    }
  }
  text.push("Maʼlumotlar "+time(result.covered_until)+" gacha tekshirilgan.");
  $("task-link-status").textContent=text.join(" ");
  $("task-link-list").replaceChildren(...result.items.map(taskLinkRow));
  $("task-link-nav").hidden=result.total<=result.limit;
  $("task-link-page").textContent=(result.offset+1)+"–"+(result.offset+result.items.length)+" / "+result.total;
  $("task-link-prev").disabled=result.offset===0;
  $("task-link-next").disabled=result.offset+result.limit>=result.total;
  $("task-link-prev").onclick=()=>refreshTaskLinks(result.offset-result.limit);
  $("task-link-next").onclick=()=>refreshTaskLinks(result.offset+result.limit);
}
async function loadTaskLinks(offset=0){
  const box=$("task-links");
  if(!box.open || box.hidden || data?.can_review_tasks!==true)return;
  const version=++taskLinkVersion;
  const category=$("task-link-category").value||"all";
  taskLinkOffset=offset;
  $("task-link-nav").hidden=true;
  $("task-link-list").replaceChildren();
  $("task-link-status").textContent="Vazifalar tekshirilmoqda…";
  try{
    const result=await request("/task-links?category="+encodeURIComponent(category)+"&offset="+offset);
    if(version!==taskLinkVersion || !box.open || box.hidden)return;
    if(offset && !result.items.length)return loadTaskLinks(0);
    renderTaskLinks(result);
  }catch(e){
    if(version!==taskLinkVersion)return;
    clearTaskLinks();
    if([401,403].includes(e.status))return resetConsole();
    $("task-link-status").textContent="Vazifalarni tekshirib boʻlmadi. Sinxronlash tugagach yangilang.";
  }
}
function refreshTaskLinks(offset=0){
  loadTaskLinks(offset).catch(()=>error("Vazifalar roʻyxatini yangilab boʻlmadi."));
}
document.getElementById("task-links").ontoggle=()=>{
  if(document.getElementById("task-links").open)refreshTaskLinks();
  else clearTaskLinks();
};
document.getElementById("task-link-category").onchange=()=>refreshTaskLinks();
document.getElementById("task-link-refresh").onclick=()=>refreshTaskLinks();
