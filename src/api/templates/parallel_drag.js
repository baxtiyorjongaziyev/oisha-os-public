"use strict";
// Bitimni sichqoncha bilan boshqa bosqichga koʻchirish. Yuborish yoʻli kartadagi "Saqlash" bilan bir xil.
const moves=new Map();
let dragged=null, moveTimer=0, moveTries=0;

function movable(lead){
  return !!data.writeback && !!data.can_write && !gapsOnly && !lead.is_deleted && !activeOp(lead.id) && !moves.has(lead.id);
}
// Yopish va saralanmaganga qaytarish tasodifan boʻlmasligi uchun faqat karta ichida qilinadi.
function dropAllowed(stage){
  return !!dragged && stage.pipeline_id===dragged.pipeline_id && stage.id!==dragged.status_id
    && stage.type!==1 && ![142,143].includes(stage.id);
}
function shownStage(lead){return moves.get(lead.id)?.status_id ?? lead.status_id;}
function draggableCard(card,lead){
  if(!movable(lead))return;
  card.draggable=true;
  card.addEventListener("dragstart",event=>{
    dragged=lead;
    event.dataTransfer.effectAllowed="move";
    event.dataTransfer.setData("text/plain",String(lead.id));
    card.classList.add("dragging");
  });
  card.addEventListener("dragend",()=>{dragged=null;renderBoard();});
}
function dropColumn(col,stage){
  col.addEventListener("dragover",event=>{
    if(!dropAllowed(stage))return;
    event.preventDefault();
    event.dataTransfer.dropEffect="move";
    col.classList.add("drop-here");
  });
  col.addEventListener("dragleave",event=>{
    if(!col.contains(event.relatedTarget))col.classList.remove("drop-here");
  });
  col.addEventListener("drop",event=>{
    if(!dropAllowed(stage))return;
    event.preventDefault();
    const lead=dragged;
    dragged=null;
    moveLead(lead,stage.id);
  });
}
async function moveLead(lead,status_id){
  if(!movable(lead))return renderBoard();
  const move={status_id,name:lead.name,saving:true};
  moves.set(lead.id,move);
  error("");
  renderBoard();
  try{
    await request("/leads/"+lead.id,{method:"PATCH",body:JSON.stringify({
      request_id:crypto.randomUUID(),revision:lead.revision,patch:{status_id}})});
  }catch(e){
    moves.delete(lead.id);
    if([401,403].includes(e.status))return resetConsole();
    if(!await load())renderBoard();
    return error("“"+lead.name+"” koʻchirilmadi. "+(e.status?e.message:"Natija nomaʼlum. Oʻzgarishlar holatini tekshiring."));
  }
  move.saving=false;
  moveTries=10;
  await load();
  followMoves();
}
// Tugagan koʻchirishlarni yopadi. Rad etilgan boʻlsa, karta eski ustuniga qaytadi va sababi chiqadi.
function settleMoves(){
  const failed=[];
  for(const [id,move] of moves){
    if(move.saving)continue;
    const op=activeOp(id);
    if(op && op.state!=="conflict")continue;
    moves.delete(id);
    const lead=data.leads.find(l=>l.id===id);
    if(op)failed.push("“"+move.name+"” koʻchirilmadi. "+operationText(op)+". Kartani ochib, oʻzgarishni bekor qiling.");
    else if(lead && lead.status_id!==move.status_id)failed.push("“"+move.name+"” boshqa bosqichda qoldi. Kartani tekshiring.");
    else if(lead)justMoved.add(id);
  }
  return failed.join(" ");
}
function followMoves(){
  if(moveTimer || !moves.size || moveTries<=0)return;
  moveTimer=setTimeout(async()=>{
    moveTimer=0;
    moveTries--;
    if(!dragged && !boardLoading)await load();
    followMoves();
  },4000);
}
