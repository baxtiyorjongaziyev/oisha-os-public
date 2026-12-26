"use strict";
// Doska: amoCRM voronkasi kabi ustunlar va ixcham kartalar.
function currency(){const code=data?.account?.currency;return code==="UZS"?"soʻm":code||"";}
function amountText(value){return Number(value).toLocaleString("uz-UZ")+(currency()?" "+currency():" (valyuta nomaʼlum)");}
function hasPrice(lead){return Number.isFinite(Number(lead.price)) && Number(lead.price)>0;}
function visibleBoardAmount(leads) {
  const priced=leads.filter(hasPrice);
  const value=priced.reduce((sum,l)=>sum+Number(l.price),0);
  return {count:priced.length,text:currency() && Number.isFinite(value) ? amountText(value) : null};
}
function renderBoardMetrics(leads) {
  const amount=visibleBoardAmount(leads), partial=data.loaded_total>data.leads.length;
  $("metric-visible").textContent=String(leads.length);
  $("metric-amount").textContent=amount.text || "—";
  $("metric-amount-note").textContent=!amount.text ? "Valyuta nomaʼlum" : partial ? "shu sahifada" : "";
  const manager=data.can_manage && !data.seller_view;
  $("metric-assignment-card").hidden=!manager;
  $("metric-assignment").textContent=manager && leads.every(l=>typeof l.assignment_status==="string") ?
    String(leads.filter(l=>l.assignment_status==="absent").length) : "—";
}
function dayStart(seconds){return Math.floor((seconds+5*3600)/86400);}
function shortDate(seconds){
  if(!Number.isFinite(seconds) || seconds<=0)return "";
  const when=new Date(seconds*1000), zone={timeZone:"Asia/Tashkent"};
  const clock=when.toLocaleTimeString("ru-RU",{...zone,hour:"2-digit",minute:"2-digit"});
  const age=dayStart(Date.now()/1000)-dayStart(seconds);
  if(age===0)return "Bugun "+clock;
  if(age===1)return "Kecha "+clock;
  return when.toLocaleDateString("ru-RU",zone);
}
function taskDot(details){
  if(!details || !("due_at" in details))return null;
  const due=details.due_at, now=Date.now()/1000;
  const [cls,text]=due===null ? ["dot-none","Vazifa yoʻq"] : due<now ? ["dot-late","Vazifa muddati oʻtgan"]
    : dayStart(due)===dayStart(now) ? ["dot-today","Vazifa bugunga"] : [null];
  if(!cls)return null;
  const dot=el("span",undefined,"card-dot "+cls);
  dot.title=text;dot.setAttribute("role","img");dot.setAttribute("aria-label",text);
  return dot;
}
// Karta bir qatoriga butun sigʻadigan teglar. Qolgani "+N" boʻladi, amoCRMʼdagi kabi.
function fittingTags(tags){
  let room=34;
  const end=tags.findIndex(name=>(room-=name.length+3)<0);
  return tags.slice(0,end===-1?tags.length:Math.max(end,1));
}
function leadCard(lead){
  const card=el("button",undefined,"lead-card"), details=data.cards?.[lead.id];card.type="button";
  cardNodes.set(lead.id,card);
  const top=el("span",undefined,"card-top");
  top.append(el("span",details?.contact||"Kontakt koʻrsatilmagan","card-contact"),el("span",shortDate(lead.created_at),"card-date"));
  card.append(top,el("strong",lead.name,"card-title"));
  if(hasPrice(lead))card.append(el("span",amountText(lead.price),"amount"));
  const tags=(lead._embedded?.tags || []).map(t=>t.name).filter(Boolean), foot=el("span",undefined,"card-tags");
  const shown=fittingTags(tags);
  foot.append(...shown.map(name=>el("span",name,"tag")));
  if(tags.length>shown.length)foot.append(el("span","+"+(tags.length-shown.length),"tag tag-more"));
  const dot=taskDot(details);if(dot)foot.append(dot);
  card.append(foot);
  if(gapsOnly)card.append(el("span",sellerLabel(lead),"card-meta"));
  if(data.searching && CLOSED.includes(lead.status_id))card.append(el("span","Yopilgan bitim","card-meta"));
  addFollowup(card,lead);
  const op=activeOp(lead.id), waiting=op?labels[op.state]:moves.has(lead.id)?"Saqlanmoqda…":"";
  if(waiting)card.append(el("span",waiting,"pending"));
  draggableCard(card,lead);
  card.addEventListener("click",()=>openLead(lead.id));
  return card;
}
const CLOSED=[142,143];
// Topilgan bitimlar oldinda turadi. Ortidan shu voronkalarning boʻsh bosqichlari: kartani ularga koʻchirish mumkin.
function searchStages(stages,leads){
  const full=new Set(leads.map(l=>l.pipeline_id+":"+shownStage(l))), used=new Set(leads.map(l=>l.pipeline_id));
  const found=s=>full.has(s.pipeline_id+":"+s.id);
  return [...stages.filter(found),...stages.filter(s=>!found(s) && used.has(s.pipeline_id) && !CLOSED.includes(s.id))];
}
function boardStages(leads,pipeline,searching){
  const stages=[];
  for(const p of data.pipelines.filter(p=>!pipeline||String(p.id)===pipeline))
    for(const s of p._embedded?.statuses || [])
      if(searching || gapsOnly || !CLOSED.includes(s.id))
        stages.push({...s,pipeline_id:p.id,title:pipeline?stageName(s.name):p.name+" / "+stageName(s.name)});
  const known=new Set(stages.map(s=>s.pipeline_id+":"+s.id));
  for(const l of leads)if(!known.has(l.pipeline_id+":"+l.status_id)){
    stages.push({id:l.status_id,pipeline_id:l.pipeline_id,title:"Bosqich #"+l.status_id});
    known.add(l.pipeline_id+":"+l.status_id);
  }
  return stages;
}
function stageColumn(stage,items){
  const col=el("section",undefined,"column"),head=el("div",undefined,"column-head");
  head.append(el("h2",stage.title),
    el("p",items.length+" ta bitim: "+(visibleBoardAmount(items).text || "summa nomaʼlum"),"stage-amount"));
  // Rang amoCRM voronka sozlamasidan keladi.
  if(/^#[0-9a-f]{6}$/i.test(stage.color||""))head.style.borderBottomColor=stage.color;
  col.append(head,...items.map(leadCard));
  dropColumn(col,stage);
  return col;
}
function renderBoard() {
  // Sudrash paytida karta oʻchib ketmasin. Tugagach doska qayta chiziladi.
  if(!data || dragged)return;
  const searching=!!data.searching, pipeline=gapsOnly||searching?"":$("pipeline").value, seller=$("seller").value;
  // Voronka boʻyicha server saralaydi.
  const leads=data.leads.filter(l=>(!seller || l.seller===seller) && !l.is_deleted);
  const showEmpty=$("show-empty").checked && !gapsOnly;
  $("count").textContent=leads.length+" ta shu sahifada";
  renderBoardMetrics(leads);
  $("board-scope").textContent=gapsOnly?"Mas’ulni tekshirish":searching?"Qidiruv: barcha voronkalar":
    (data.pipelines.find(p=>String(p.id)===pipeline)?.name || "Sotuv bo‘limi");
  $("show-empty").disabled=gapsOnly;
  const all=boardStages(leads,pipeline,searching), stages=searching && !gapsOnly?searchStages(all,leads):all, board=$("board");
  const before=measureCards(), list=listMode(), view=[pipeline,seller,searching,gapsOnly,list].join();
  // Telefonda har ustun alohida aylanadi: yangilanishda joyi saqlanadi.
  const depth=new Map([...columnNodes].map(([key,col])=>[key,col.scrollTop]));
  const listDepth=board.scrollTop;
  cardNodes=new Map();columnNodes=new Map();
  board.replaceChildren();
  showLayout();
  const inbox=unsortedColumn(searching?$("pipeline").value:pipeline,seller,showEmpty && !searching);
  if(inbox){columnNodes.set("unsorted",inbox);board.append(inbox);}
  if(searching && !leads.length && inbox)return;
  if(!stages.length || (!leads.length && (searching || !showEmpty))){
    board.append(el("p",searching ? "Bitim topilmadi. Ism, bitim raqami yoki telefonning oxirgi 4 ta raqamini yozib koʻring." : !stages.length && !gapsOnly ? "Hali bitim yoki voronka yuklanmagan."
      : "Filtrga mos bitim yoʻq. Qidiruv yoki filtrni oʻzgartiring.","empty"));
    return;
  }
  if(gapsOnly && data.followup)sortFollowupStages(stages,leads);
  if(list){
    board.append(leadList(all,leads));
    if(view===boardView)board.scrollTop=listDepth;
    return playBoard(before,view);
  }
  for(const stage of stages){
    const items=leads.filter(l=>l.pipeline_id===stage.pipeline_id&&shownStage(l)===stage.id);
    // "Saralanmagan" arizalar bitim emas, ularni unsortedColumn alohida ustunda koʻrsatadi.
    if(!items.length && (!showEmpty || stage.type===1))continue;
    const col=stageColumn(stage,items), key=stage.pipeline_id+":"+stage.id;
    columnNodes.set(key,col);
    board.append(col);
  }
  // Hamma ustun qoʻshilgach: ertaroq oʻlchansa, doska boshiga qaytib qoladi.
  if(view===boardView)for(const [key,col] of columnNodes)if(depth.get(key))col.scrollTop=depth.get(key);
  playBoard(before,view);
}
