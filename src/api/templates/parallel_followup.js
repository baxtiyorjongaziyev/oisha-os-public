"use strict";
const followupLabels={
  day:"Kamida 24 soat kechikkan", late:"24 soatdan kam kechikkan",
  none:"Ochiq vazifa yoʻq", unknown:"Holati noaniq", planned:"Rejada"
};
let followupChoice="all";

function followupQuery(review){
  if(!review)followupChoice="all";
  return "&followup="+encodeURIComponent(followupChoice);
}
function chooseFollowup(key){
  if(!gapsOnly || !requestedGaps || !data?.followup)return;
  clearTimeout(searchTimer);
  offset=0;
  followupChoice=key;
  $("board").scrollLeft=0;
  refreshBoard(true);
}
function showFollowup(snapshot,visible){
  const block=$("task-review"), filters=$("task-filters"), note=$("task-coverage");
  block.hidden=!visible;
  if(!visible){
    filters.replaceChildren();
    note.textContent="";
    return;
  }
  const report=snapshot?.followup;
  filters.hidden=!report;
  if(!report){
    followupChoice="all";
    filters.replaceChildren();
    note.textContent="Vazifalar holatini tasdiqlab boʻlmadi. Muddatlar boʻyicha saralash vaqtincha oʻchirilgan.";
    return;
  }
  followupChoice=report.selected;
  note.textContent="Har bir bitim bir marta sanaladi. Avval muddati eng koʻp oʻtgan vazifalar koʻrsatiladi. Maʼlumotlar "+time(report.checked_at)+" gacha tekshirilgan.";
  const total=Object.values(report.counts).reduce((sum,n)=>sum+n,0);
  const choices={all:"Barchasi",...followupLabels};
  for(const [index,key] of Object.keys(choices).entries()){
    let button=filters.children[index];
    if(!button){
      button=el("button");button.type="button";
      button.onclick=()=>chooseFollowup(key);
      filters.append(button);
    }
    button.textContent=choices[key]+" · "+(key==="all"?total:report.counts[key]);
    button.setAttribute("aria-pressed",String(key===report.selected));
  }
}
function addFollowup(card,lead){
  const item=data.followup?.items?.[lead.id];
  if(!gapsOnly || !item || !followupLabels[item.state])return;
  const label=followupLabels[item.state]+(item.due_at?" · "+time(item.due_at):"");
  card.append(el("span",label,"task-deadline task-"+item.state));
}
function sortFollowupStages(stages,leads){
  const priority=new Map();
  for(const l of leads){
    const key=l.pipeline_id+":"+l.status_id;
    if(!priority.has(key))priority.set(key,priority.size);
  }
  const order=s=>priority.get(s.pipeline_id+":"+s.id)??stages.length;
  stages.sort((a,b)=>order(a)-order(b));
}

function sellerLabel(lead) {
  if(lead.assignment_status==="absent")return "Sotuvchi belgilanmagan";
  if(lead.assignment_status==="invalid")return "Sotuvchi maydonini tekshiring";
  const name=lead.seller?"Sotuvchi: "+lead.seller:"Sotuvchi nomi yoʻq";
  return lead.assignment_status==="unmapped"?name+" · Faol akkauntga mosligi tasdiqlanmadi":name;
}
