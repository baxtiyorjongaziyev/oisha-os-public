"use strict";
// Bitim kartasidagi yozishma: har bir suhbat alohida, eng yangi xabar pastda.
let chatView=null;
const CHAT_FAILED="Yozishmani tekshirib boʻlmadi. Keyinroq qayta oching.";
function clearChats(){
  if(chatView)clearTimeout(chatView.timer);
  chatView=null;
  $("chats").replaceChildren();$("chats").hidden=true;
}
function currentChats(view){
  return view===chatView && view.version===detailVersion && $("detail").open;
}
function chatFailure(view,e){
  view.chats=[];view.unclear=0;view.canTie=false;view.note=e.message || CHAT_FAILED;
  view.denied=[401,403,404].includes(e.status);
}
function chatRequestFailed(view,e){
  if(!currentChats(view))return;
  chatFailure(view,e);paintChats(view);
}
function checkedChat(chat){
  if(!chat || typeof chat.id!=="string" || !Array.isArray(chat.messages) || typeof chat.problem!=="string")
    throw Error(CHAT_FAILED);
  // A problem response is authoritative, including an empty or newly private history.
  return {...chat,messages:chat.problem?[]:chat.messages,more:!chat.problem && chat.more,page:1};
}
function chatBubble(m){
  const row=el("article",undefined,"chat-msg chat-"+(m.side==="client"?"client":"team"));
  if(m.file)row.append(el("span",m.file,"chat-file"));
  row.append(el("p",m.text,"chat-text"),el("span",(m.side==="client"?"Mijoz":"Biz")+" · "+time(m.at),"chat-time"));
  return row;
}
function mergeChat(old,next){
  const all=new Map([...(old || []),...next].map(m=>[m.id,m]));
  return [...all.values()].sort((a,b)=>a.at-b.at);
}
async function olderMessages(view,chat,button){
  if(!currentChats(view) || view.busy || view.denied || !view.chats.includes(chat))return;
  view.busy=true;clearTimeout(view.timer);
  button.disabled=true;
  try{
    const page=(chat.page || 1)+1, next=checkedChat(await request("/leads/"+view.id+"/chats/"+chat.id+"?page="+page));
    if(!currentChats(view))return;
    if(next.id!==chat.id)throw Error(CHAT_FAILED);
    if(next.problem)throw Error(next.problem);
    chat.page=page;chat.more=next.more;chat.messages=mergeChat(chat.messages,next.messages);
    paintChats(view);
  }catch(e){if(currentChats(view)){chatFailure(view,e);paintChats(view);}}
  finally{view.busy=false;if(currentChats(view) && !view.denied)watchChats(view);}
}
// Yozilayotgan matn kartaning yangilanishida yoʻqolmaydi. Har bir matn bitta raqam bilan yuboriladi.
const chatDrafts=new Map();
function replyBox(view,chat){
  const key=view.id+"/"+chat.id;
  let draft=chatDrafts.get(key);
  if(!draft){
    draft={id:null,state:"new",node:el("div",undefined,"chat-reply"),area:el("textarea",undefined,"chat-input"),
      button:el("button","Yuborish","primary"),status:el("p","","subtle")};
    draft.area.rows=3;draft.area.maxLength=4096;draft.area.placeholder="Mijozga javob";
    draft.area.setAttribute("aria-label","Mijozga javob");draft.status.setAttribute("role","status");
    draft.button.type="button";
    draft.node.append(draft.area,draft.button,draft.status);
    chatDrafts.set(key,draft);
  }
  draft.button.onclick=()=>pressReply(view,chat,draft);
  return draft.node;
}
function showReply(draft,state,message){
  draft.state=state;draft.status.textContent=message;
  if(state==="sent")draft.area.value="";
  if(["sent","failed","new"].includes(state))draft.id=null;
  draft.area.disabled=!["sent","failed","new"].includes(state);
  draft.button.disabled=state==="busy";
  draft.button.textContent={sending:"Natijani tekshirish",lost:"Natijani tekshirish",missing:"Yuborish",
    unknown:"Tekshirdim, yangi xabar"}[state] || "Yuborish";
}
async function pressReply(view,chat,draft){
  if(draft.state==="busy")return;
  if(draft.state==="unknown"){draft.area.value="";return showReply(draft,"new","");}
  const path="/leads/"+view.id, check=["sending","lost"].includes(draft.state), text=draft.area.value;
  if(!check && (!text.trim() || !chat.messages.length))return;
  if(!draft.id)draft.id=crypto.randomUUID();
  showReply(draft,"busy",check ? "Tekshirilmoqda…" : "Yuborilmoqda…");
  try{
    const result=check ? await request(path+"/chat-replies/"+draft.id)
      : await request(path+"/chats/"+chat.id+"/reply",{method:"POST",body:JSON.stringify(
        {request_id:draft.id,text,seen:chat.messages[chat.messages.length-1].id})});
    showReply(draft,result.state,result.message);
  }catch(e){
    // Raqam saqlanadi: kechikkan birinchi soʻrov ham, takrori ham bitta xabar boʻlib qoladi.
    if(check && e.status===404)showReply(draft,"missing",e.message+" Yana yuborish mumkin.");
    else if(!check && e.status>=400 && e.status<500)showReply(draft,"failed",e.message);
    else showReply(draft,"lost","Javob kelmadi. Natijani tekshiring.");
  }
  if(currentChats(view))refreshChats(view).catch(e=>chatRequestFailed(view,e));
}
function chatBox(view,chat){
  const box=el("div",undefined,"chat-box");
  box.append(el("h4",chat.channel));
  if(chat.problem)box.append(el("p",chat.problem,"subtle"));
  if(chat.more){
    const older=el("button","Oldingi xabarlar","chat-older");older.type="button";
    older.onclick=()=>olderMessages(view,chat,older);box.append(older);
  }
  box.append(...chat.messages.map(chatBubble));
  if(!chat.problem && !chat.messages.length)box.append(el("p","Xabar yoʻq.","subtle"));
  if(chat.reply && !chat.problem)box.append(chat.reply.on ? replyBox(view,chat) : el("p",chat.reply.why,"subtle"));
  if(chat.advice)box.append(sellerChatTools(view,chat));
  return box;
}
function paintChats(view){
  const root=$("chats"), typing=document.activeElement;
  root.hidden=!view.chats.length && !view.unclear && !view.note && !view.canTie;
  root.replaceChildren(el("h3","Mijoz bilan yozishma"),...view.chats.map(chat=>chatBox(view,chat)));
  if(view.unclear)root.append(el("p","Bitimga aniq bogʻlanmagan suhbatlar soni "+view.unclear+". Ularni amoCRMʼda oching.","subtle"));
  if(view.note)root.append(el("p",view.note,"subtle"));
  if(view.canTie)root.append(tieTool(view));
  if(typing?.className==="chat-input" && root.contains(typing))typing.focus();
}
async function refreshChats(view){
  if(!currentChats(view) || view.busy || view.denied)return;
  view.busy=true;clearTimeout(view.timer);
  const before=JSON.stringify([view.chats,view.unclear,view.note,view.canTie]);
  try{
    const result=await request("/leads/"+view.id+"/chats");
    if(!currentChats(view))return;
    if(!result || !Array.isArray(result.chats) || !Number.isInteger(result.unclear) || result.unclear<0)
      throw Error(CHAT_FAILED);
    // Fresh page one replaces all retained pages; deleted or hidden text must not survive a merge.
    view.chats=result.chats.map(checkedChat);
    view.unclear=result.unclear;view.note="";view.canTie=result.can_tie===true;
  }catch(e){if(currentChats(view))chatFailure(view,e);}
  finally{view.busy=false;}
  if(!currentChats(view))return;
  if(JSON.stringify([view.chats,view.unclear,view.note,view.canTie])!==before){
    const feed=$("feed"), atEnd=feed.scrollHeight-feed.scrollTop-feed.clientHeight<80;
    paintChats(view);
    if(atEnd)scrollFeed();
  }
  if(!view.denied)watchChats(view);
}
function watchChats(view){
  clearTimeout(view.timer);
  view.timer=setTimeout(()=>{
    if(!currentChats(view) || view.denied)return;
    if(document.hidden)watchChats(view);
    else refreshChats(view).catch(e=>chatRequestFailed(view,e));
  // Eski xabarlarni oʻqiyotgan odamning sahifasi har yarim daqiqada yigʻilib ketmasin.
  },view.chats.some(c=>c.page>1) ? 300000 : 30000);
}
function loadChats(id,version){
  clearChats();
  chatView={id,version,chats:[],unclear:0,note:"Yozishma yuklanmoqda…",busy:false,denied:false};
  const view=chatView;
  paintChats(view);
  return refreshChats(view).catch(e=>chatRequestFailed(view,e));
}
