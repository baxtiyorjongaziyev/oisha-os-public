"use strict";
// Telefonda koʻchirish: kartani bosib turib sudrash yoki bosqichni roʻyxatdan tanlash. Qoidalar va yuborish parallel_drag.js da.
const HOLD_MS=350, SLOP=10, EDGE=44;
let press=null, hold=null, sheetLead=null;

function buzz(ms){if(typeof navigator!=="undefined")navigator.vibrate?.(ms);}
function endPress(){clearTimeout(press?.timer);press=null;}
function touchStart(event){
  if(hold)return;
  endPress();
  const card=event.touches.length===1 && event.target.closest?.(".lead-card"), lead=card && cardLeads.get(card);
  if(!lead)return;
  const {clientX:x,clientY:y}=event.touches[0];
  press={card,lead,x,y};
  press.timer=setTimeout(pickUp,HOLD_MS);
}
function pickUp(){
  const {card,lead,x,y}=press;
  press=null;
  if(!card.isConnected || dragged || !movable(lead))return;
  const spot=card.getBoundingClientRect(), ghost=card.cloneNode(true);
  dragged=lead;
  ghost.className="lead-card drag-ghost";
  ghost.setAttribute("aria-hidden","true");
  ghost.style.width=spot.width+"px";
  document.body.append(ghost);
  card.classList.add("dragging");
  $("board").classList.add("carrying");
  hold={card,lead,ghost,x,y,startX:x,startY:y,left:x-spot.left,top:y-spot.top,gx:spot.left,gy:spot.top,
    scale:1,tilt:0,calm:!motionAllowed(),moved:false,edge:0,stepAt:0,scroll:null,reach:0,column:null,at:performance.now()};
  buzz(12);
  carry(hold.at);
}
function touchMove(event){
  const finger=event.touches[0];
  if(press && Math.hypot(finger.clientX-press.x,finger.clientY-press.y)>SLOP)endPress();
  if(!hold)return;
  // Karta qoʻlda turganda sahifa aylanmaydi.
  if(event.cancelable)event.preventDefault();
  hold.x=finger.clientX;hold.y=finger.clientY;
  if(Math.hypot(hold.x-hold.startX,hold.y-hold.startY)>SLOP)hold.moved=true;
}
function touchEnd(event){
  endPress();
  if(!hold)return;
  // Aks holda qoʻl uzilgach karta ochilib ketadi.
  if(event.cancelable)event.preventDefault();
  if(event.touches.length)return;
  const {lead,moved}=hold;
  putDown(moved?aimedStage():null);
  if(!moved)openStages(lead);
}
function columnShift(col,frame){
  const spot=col.getBoundingClientRect();
  return spot.left+spot.width/2-frame.left-frame.width/2;
}
function centreColumn(){
  const board=$("board"), frame=board.getBoundingClientRect();
  return [...board.children].reduce((best,col)=>
    best && Math.abs(columnShift(best,frame))<=Math.abs(columnShift(col,frame))?best:col,null);
}
// Telefonda ekranda bitta ustun turadi: barmoq chetda boʻlsa ham oʻrtadagi ustun tanlanadi.
function aimedColumn(){
  const middle=centreColumn(), frame=$("board").getBoundingClientRect();
  if(!middle || middle.getBoundingClientRect().width>frame.width*.6)return middle;
  const y=Math.min(Math.max(hold.y,frame.top+4),frame.bottom-20);
  return document.elementFromPoint(hold.x,y)?.closest(".column") || null;
}
function aimedStage(){
  const stage=columnStages.get(aimedColumn());
  return stage && dropAllowed(stage)?stage:null;
}
function edgeSide(frame){
  const gone=hold.x-hold.startX;
  if(hold.x<frame.left+EDGE && gone<-SLOP)return -1;
  return hold.x>frame.right-EDGE && gone>SLOP?1:0;
}
function scrollBoard(now,ease){
  const board=$("board"), frame=board.getBoundingClientRect(), edge=edgeSide(frame);
  if(edge!==hold.edge){hold.edge=edge;hold.stepAt=now+200;}
  if(edge && now>=hold.stepAt){
    const next=edge>0?centreColumn()?.nextElementSibling:centreColumn()?.previousElementSibling;
    if(next){
      const far=board.scrollWidth-board.clientWidth;
      hold.reach=board.scrollLeft;
      hold.scroll=Math.min(Math.max(board.scrollLeft+columnShift(next,frame),0),far);
    }
    hold.stepAt=now+750;
  }
  if(hold.scroll===null)return;
  hold.reach+=(hold.scroll-hold.reach)*Math.min(1,ease*.6);
  if(Math.abs(hold.scroll-hold.reach)<1)hold.reach=hold.scroll;
  board.scrollLeft=hold.reach;
  if(hold.reach===hold.scroll)hold.scroll=null;
}
function carry(now){
  if(!hold)return;
  if(!hold.card.isConnected)return putDown(null);
  const ease=hold.calm?1:1-Math.exp(-Math.max(now-hold.at,0)/45);
  hold.at=now;
  scrollBoard(now,ease);
  const dx=hold.x-hold.left-hold.gx, dy=hold.y-hold.top-hold.gy;
  hold.gx+=dx*ease;hold.gy+=dy*ease;
  if(!hold.calm){
    hold.scale+=(1.04-hold.scale)*ease;
    hold.tilt+=(Math.min(Math.max(dx*.12,-6),6)-hold.tilt)*ease;
  }
  hold.ghost.style.transform="translate("+hold.gx+"px,"+hold.gy+"px) rotate("+hold.tilt+"deg) scale("+hold.scale+")";
  const column=aimedStage()?aimedColumn():null;
  if(column!==hold.column){
    hold.column?.classList.remove("drop-here");
    column?.classList.add("drop-here");
    if(column)buzz(8);
    hold.column=column;
  }
  requestAnimationFrame(carry);
}
function putDown(stage){
  const {lead,ghost,card,column}=hold;
  hold=null;dragged=null;
  card.classList.remove("dragging");
  column?.classList.remove("drop-here");
  $("board").classList.remove("carrying");
  if(stage)moveLead(lead,stage.id);
  else renderBoard();
  land(ghost,cardNodes.get(lead.id),!!stage);
}
// Karta barmoq ostidan yangi joyiga silliq tushadi.
function land(ghost,node,reveal){
  const done=()=>ghost.remove();
  if(!motionAllowed() || !node){
    if(node && reveal)node.scrollIntoView({block:"nearest",inline:"nearest"});
    return done();
  }
  node.getAnimations().forEach(a=>a.cancel());
  if(reveal)node.scrollIntoView({block:"nearest",inline:"nearest"});
  const to=node.getBoundingClientRect(), frame=$("board").getBoundingClientRect();
  const seen=to.right>frame.left && to.left<frame.right && to.bottom>frame.top && to.top<frame.bottom;
  const end=seen?{transform:"translate("+to.left+"px,"+to.top+"px)"}:{opacity:0};
  const flight=ghost.animate([{transform:ghost.style.transform},end],{duration:seen?280:180,easing:EASE,fill:"forwards"});
  if(seen)node.animate([{opacity:0},{opacity:0}],{duration:270});
  flight.onfinish=flight.oncancel=done;
}

function openStages(lead){
  if(!movable(lead))return false;
  const pipeline=data.pipelines.find(p=>p.id===lead.pipeline_id);
  const stages=(pipeline?._embedded?.statuses || []).map(s=>({...s,pipeline_id:pipeline.id}))
    .filter(s=>s.id===lead.status_id || canDrop(lead,s));
  sheetLead=lead;
  $("sheet-lead").textContent=lead.name;
  $("sheet-list").replaceChildren(...stages.map(stage=>{
    const here=stage.id===lead.status_id, row=el("button",undefined,"sheet-row"), dot=el("span",undefined,"sheet-dot");
    row.type="button";row.disabled=here;
    if(/^#[0-9a-f]{6}$/i.test(stage.color||""))dot.style.backgroundColor=stage.color;
    row.append(dot,el("span",stageName(stage.name)));
    if(here)row.append(el("small","Hozir shu yerda"));
    row.onclick=()=>chooseStage(stage);
    return row;
  }));
  $("stage-sheet").showModal();
  return true;
}
function chooseStage(stage){
  const lead=sheetLead;
  $("stage-sheet").close();
  if($("detail").open)$("detail").close();
  if(!lead || !movable(lead) || !canDrop(lead,stage))return error("“"+(lead?.name||"")+"” koʻchirilmadi. Kartani qayta ochib tekshiring.");
  const sent=moveLead(lead,stage.id);
  cardNodes.get(lead.id)?.scrollIntoView({behavior:motionAllowed()?"smooth":"auto",block:"nearest",inline:"center"});
  return sent;
}
function unsavedCard(){
  try{cardPatch();return true;}catch(e){return e.message!==NOTHING_CHANGED;}
}
function showPane(name){
  $("edit").setAttribute("data-pane",name);
  $("pane-info").setAttribute("aria-pressed",String(name==="info"));
  $("pane-feed").setAttribute("aria-pressed",String(name==="feed"));
  if(name==="feed")scrollFeed();
}
// Klaviatura ochilganda karta qolgan joyga sigʻadi, yozish maydoni yopilib qolmaydi.
function fitKeyboard(view){
  const fit=()=>{
    const style=document.documentElement.style;
    style.setProperty("--seen-height",view.height+"px");
    style.setProperty("--seen-top",view.offsetTop+"px");
  };
  view.addEventListener("resize",fit);
  view.addEventListener("scroll",fit);
  fit();
}

$("board").addEventListener("touchstart",touchStart,{passive:true});
$("board").addEventListener("touchmove",touchMove,{passive:false});
$("board").addEventListener("touchend",touchEnd);
$("board").addEventListener("touchcancel",()=>{endPress();if(hold)putDown(null);});
$("board").addEventListener("scroll",()=>{if(!hold)endPress();},{passive:true,capture:true});
$("board").addEventListener("contextmenu",event=>{if(hold || press)event.preventDefault();});
$("stage-open").onclick=()=>{
  if(!selected)return;
  if(unsavedCard())$("edit-status").textContent="Avval kartaga yozganingizni saqlang, keyin bosqichni oʻzgartiring.";
  else if(!openStages(selected))$("edit-status").textContent="Bu bitimni hozir koʻchirib boʻlmaydi.";
};
$("sheet-close").onclick=()=>$("stage-sheet").close();
$("stage-sheet").onclick=event=>{if(event.target===$("stage-sheet"))$("stage-sheet").close();};
$("stage-sheet").onclose=()=>{sheetLead=null;};
$("pane-info").onclick=()=>showPane("info");
$("pane-feed").onclick=()=>showPane("feed");
if(globalThis.visualViewport)fitKeyboard(globalThis.visualViewport);
