"use strict";
// Qoʻngʻiroq yozuvi: audio faqat tugma bosilganda yuklanadi. Manba manzili sahifaga chiqmaydi.
async function recordingProblem(url){
  // <audio> xato sababini aytmaydi, shuning uchun bitta baytni soʻrab serverning javobini oʻqiymiz.
  try{
    const response=await fetch(url,{cache:"no-store",credentials:"same-origin",headers:{Range:"bytes=0-0"}});
    if(response.ok)return "Brauzer bu yozuvni ocha olmadi. Uni amoCRMʼda tinglang.";
    if(response.status===401)return "Panelga qayta kiring.";
    if(response.status===403)return "Yozuvni tinglashga ruxsat yoʻq.";
    const body=await response.json().catch(()=>({}));
    if(typeof body.detail==="string")return body.detail;
  }catch(e){/* aloqa yoʻq: pastdagi umumiy xabar */}
  return "Yozuvni hozir olib boʻlmadi. Birozdan keyin qayta bosing.";
}
function callPath(leadId,note,what){
  return "/leads/"+leadId+"/calls/"+note.id+"/"+what+(note.contact_id?"?contact="+note.contact_id:"");
}
async function contactCalls(leadId){
  // Telefoniya qoʻngʻiroqni koʻpincha kontaktga yozadi. Ular ochilmasa ham, tarix koʻrinadi.
  try{return {calls:(await request("/leads/"+leadId+"/calls")).calls || [],problem:""};}
  catch(e){return {calls:[],problem:e.status===403?"":"Kontakt qoʻngʻiroqlarini hozir olib boʻlmadi. Kartani qayta oching."};}
}
function callText(leadId,note){
  const more=el("details",undefined,"call-text"), text=el("p","","feed-text");
  let asked=false;
  more.append(el("summary","Suhbat matni"),text);
  more.addEventListener("toggle",async()=>{
    if(!more.open || asked)return;
    asked=true;text.textContent="Matn yuklanmoqda…";
    try{text.textContent=(await request(callPath(leadId,note,"transcript"))).text;}
    catch(e){asked=false;text.textContent=e.status===403?"Matnni oʻqishga ruxsat yoʻq.":e.message;}
  });
  return more;
}
function callPlayer(leadId,note){
  const box=el("div",undefined,"call-player");
  if(!note.call.duration){
    // 0 soniya: javobsiz qoʻngʻiroq, yozuv boʻlmaydi.
    box.append(el("span","Yozuv yoʻq","subtle"));
    return box;
  }
  const button=el("button","▶ Tinglash","call-play"), status=el("span","","subtle");
  button.type="button";status.setAttribute("role","status");
  button.addEventListener("click",()=>{
    const url=API+callPath(leadId,note,"recording"), audio=el("audio");
    audio.controls=true;audio.preload="auto";audio.src=url;
    audio.setAttribute("aria-label","Qoʻngʻiroq yozuvi");
    button.disabled=true;status.textContent="Yozuv yuklanmoqda…";
    // Bir vaqtda faqat bitta yozuv eshitiladi.
    audio.addEventListener("play",()=>document.querySelectorAll(".call-player audio").forEach(other=>{if(other!==audio)other.pause();}));
    // Tarix qayta chizilsa, sahifadan tushgan yozuv yashirin gapirib turmasin.
    audio.addEventListener("timeupdate",()=>{if(!audio.isConnected)audio.pause();});
    audio.addEventListener("loadedmetadata",()=>{status.textContent="";button.remove();},{once:true});
    audio.addEventListener("error",async()=>{
      audio.remove();
      if(!button.isConnected)box.prepend(button);
      status.textContent=await recordingProblem(url);
      button.disabled=false;
    },{once:true});
    box.prepend(audio);
    audio.play().catch(()=>{/* xato "error" hodisasida koʻrsatiladi */});
  });
  box.append(button,status,callText(leadId,note));
  return box;
}
// Karta yopilsa, ovoz ham toʻxtaydi.
document.getElementById("detail")?.addEventListener("close",()=>
  document.querySelectorAll(".call-player audio").forEach(audio=>audio.pause()));
