"use strict";
let salesVersion=0, salesCoverage=0, salesAsOf=0;
function salesDay(ts){return Math.floor((ts+5*3600)/86400);}
const salesPanel=document.getElementById("sales-report");
function resetSalesReport(next){
  salesPanel.hidden=!next.can_manage || !!next.seller_view;
  const plan=$("sales-plan");
  plan.hidden=salesPanel.hidden || !next.can_view_sales_plan;
  if(plan.hidden)clearPlan();
  if(salesPanel.hidden){
    salesPanel.open=false;
    clearSales();
  }else if(salesPanel.open && next.leads_fresh && salesCoverage &&
           (next.leads_covered_until>salesCoverage || salesDay(Date.now()/1000)!==salesDay(salesAsOf))){
    loadSalesReport().catch(clearSales);
  }else if(salesPanel.open && !next.leads_fresh){
    clearSales();
    $("sales-stamp").textContent="Sinxronlash tekshirilmoqda. Keyinroq hisobotni yangilang.";
  }
}
function clearSales(){
  salesVersion++;
  clearPlan();
  salesCoverage=salesAsOf=0;
  $("sales-body").replaceChildren();
  $("sales-stamp").textContent="";
  $("sales-refresh").disabled=false;
}
function salesTime(ts){
  return new Date(ts*1000).toLocaleString("uz-UZ",{
    timeZone:"Asia/Tashkent",dateStyle:"short",timeStyle:"short"
  });
}
function salesNumber(value){
  return Number.isSafeInteger(value)?value.toLocaleString("uz-UZ"):"Nomaʼlum";
}
function showSales({team,groups,currency,covered_until,as_of}){
  salesCoverage=covered_until;
  salesAsOf=as_of;
  const body=$("sales-body");
  $("sales-stamp").textContent="Toshkent vaqti bilan "+salesTime(as_of)+
    " · Sinxronlash "+salesTime(covered_until)+" gacha";
  const metrics=el("div",undefined,"sales-metrics");
  for(const [label,key] of [["Jami bitimlar","total"],["Ochiq","open"],["Yutilgan","won"],["Yoʻqotilgan","lost"]]){
    const card=el("div");
    card.append(el("span",label),el("strong",salesNumber(team[key])));
    metrics.append(card);
  }
  body.append(metrics);
  const value=Number.isSafeInteger(team.month_value) && currency ?
    salesNumber(team.month_value)+" "+currency:"nomaʼlum";
  body.append(el("p","Shu oyda yutilgan bitimlar qiymati — "+value+". Bu summa tushumdan farq qilishi mumkin."));
  const table=el("table"),header=el("tr"),wrapper=el("div",undefined,"sales-scroll");
  table.append(el("caption","Sotuvchilar boʻyicha bitimlar"));
  const columns=[["Jami","total"],["Ochiq","open"],["24 soat va ortiq yangilanmagan","idle24"],
    ["72 soat va ortiq","idle72"],["Bugun yutilgan","today_won"],["7 kunda yutilgan","week_won"],
    ["Shu oyda yutilgan","month_won"]];
  for(const text of ["Sotuvchi",...columns.map(pair=>pair[0])]){
    const th=el("th",text);
    th.scope="col";
    header.append(th);
  }
  table.append(header);
  for(const item of [...groups,{...team,name:"Jami"}]){
    const row=el("tr"),name=el("th",item.name);
    name.scope="row";
    row.append(name);
    for(const [,key] of columns)row.append(el("td",salesNumber(item[key])));
    table.append(row);
  }
  wrapper.tabIndex=0;
  wrapper.append(table);
  body.append(wrapper,el("p","Muddat oxirgi CRM oʻzgarishidan hisoblanadi. 72 soatlik bitimlar 24 soatlik ustunga ham kiradi."));
  if(team.unknown_updated || team.unknown_closed){
    body.append(el("p","Yangilanish vaqti nomaʼlum — "+team.unknown_updated+
      ". Yutilgan bitimlarda yopilish vaqti nomaʼlum — "+team.unknown_closed+"."));
  }
}
async function loadSalesReport(){
  clearSales();
  if(salesPanel.hidden || !salesPanel.open)return;
  const version=salesVersion;
  $("sales-refresh").disabled=true;
  $("sales-stamp").textContent="Hisobot yuklanmoqda…";
  try{
    const result=await request("/sales-report");
    if(version===salesVersion && salesPanel.open)showSales(result);
  }catch(e){
    if(version!==salesVersion)return;
    if([401,403].includes(e.status))return resetConsole();
    $("sales-body").replaceChildren();
    $("sales-stamp").textContent="Joriy maʼlumotlarni tekshirib boʻlmadi. Keyinroq qayta urinib koʻring.";
  }finally{
    if(version===salesVersion)$("sales-refresh").disabled=false;
  }
}
salesPanel.ontoggle=loadSalesReport;
document.getElementById("sales-refresh").onclick=loadSalesReport;

let planVersion=0;
function clearPlan(){
  planVersion++;
  $("plan-body").replaceChildren();
  $("plan-stamp").textContent="";
  $("plan-refresh").disabled=false;
}
function renderPlan(plan){
  const container=$("plan-body");
  $("plan-stamp").textContent=plan.month+" · Toshkent vaqti bilan "+salesTime(plan.as_of)+
    ". CRM maʼlumotlari "+salesTime(plan.covered_until)+" gacha.";
  const table=el("table"),header=el("tr"),wrapper=el("div",undefined,"sales-scroll");
  table.append(el("caption","Xizmat tushumi va oylik reja · soʻm"));
  const cols=[["Yutuqlar","won"],["Reja","plan"],["Tushum","revenue"],
    ["Bajarildi","pct"],["Oy oxiri taxmini","forecast"],["Hisoblangan bonus","bonus"]];
  for(const text of ["Sotuvchi",...cols.map(([label])=>label)]){
    const cell=el("th",text);
    cell.scope="col";
    header.append(cell);
  }
  table.append(header);
  for(const row of plan.rows){
    const line=el("tr"),name=el("th",row.name);
    name.scope="row";
    line.append(name);
    for(const [,key] of cols){
      const value=row[key];
      line.append(el("td",key==="pct" && Number.isFinite(value)?value+"%":salesNumber(value)));
    }
    table.append(line);
  }
  wrapper.tabIndex=0;
  wrapper.append(table);
  container.append(wrapper,el("p","Tushumga Airtableʼda shu sotuvchiga bevosita biriktirilgan xizmat haqlari kiradi. Davlat boji va tranzit summalari chiqarilgan."));
  if(plan.other_links)container.append(el("p","Sotuv roʻyxatidan tashqaridagi kirimlar — "+plan.other_links+" ta."));
  if(plan.unassigned_wins)container.append(el("p","Sotuvchisi tasdiqlanmagan yutuqlar — "+plan.unassigned_wins+" ta."));
  if(plan.date_conflicts)container.append(el("p","Yopilish sanasi yaratilishidan oldin boʻlgan "+plan.date_conflicts+" ta bitim bu hisobga kiritilmadi."));
  if(plan.rows.some(row=>row.bonus===null))container.append(el("p","Bonus qoidalari farq qilgan joyda summa koʻrsatilmadi."));
}
async function loadPlan(){
  clearPlan();
  if(!salesPanel.open || $("sales-plan").hidden)return;
  const version=planVersion;
  $("plan-refresh").disabled=true;
  $("plan-stamp").textContent="Tushum tekshirilmoqda…";
  try{
    const result=await request("/sales-plan");
    if(version===planVersion && salesPanel.open && !$("sales-plan").hidden)renderPlan(result);
  }catch(e){
    if(version!==planVersion)return;
    if([401,403].includes(e.status))return resetConsole();
    $("plan-body").replaceChildren();
    $("plan-stamp").textContent="Tushum yoki CRM maʼlumotlarini tasdiqlab boʻlmadi. Keyinroq qayta urinib koʻring.";
  }finally{
    if(version===planVersion)$("plan-refresh").disabled=false;
  }
}
document.getElementById("plan-refresh").onclick=loadPlan;
