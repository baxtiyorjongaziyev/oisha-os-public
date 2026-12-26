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
  view.chats=[];view.unclear=0;view.note=e.message || CHAT_FAILED;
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
  return box;
}
function paintChats(view){
  const root=$("chats");
  root.hidden=!view.chats.length && !view.unclear && !view.note;
  root.replaceChildren(el("h3","Mijoz bilan yozishma"),...view.chats.map(chat=>chatBox(view,chat)));
  if(view.unclear)root.append(el("p","Bitimga aniq bogʻlanmagan suhbatlar soni "+view.unclear+". Ularni amoCRMʼda oching.","subtle"));
  if(view.note)root.append(el("p",view.note,"subtle"));
}
async function refreshChats(view){
  if(!currentChats(view) || view.busy || view.denied)return;
  view.busy=true;clearTimeout(view.timer);
  const before=JSON.stringify([view.chats,view.unclear,view.note]);
  try{
    const result=await request("/leads/"+view.id+"/chats");
    if(!currentChats(view))return;
    if(!result || !Array.isArray(result.chats) || !Number.isInteger(result.unclear) || result.unclear<0)
      throw Error(CHAT_FAILED);
    // Fresh page one replaces all retained pages; deleted or hidden text must not survive a merge.
    view.chats=result.chats.map(checkedChat);
    view.unclear=result.unclear;view.note="";
  }catch(e){if(currentChats(view))chatFailure(view,e);}
  finally{view.busy=false;}
  if(!currentChats(view))return;
  if(JSON.stringify([view.chats,view.unclear,view.note])!==before){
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
  },30000);
}
function loadChats(id,version){
  clearChats();
  chatView={id,version,chats:[],unclear:0,note:"Yozishma yuklanmoqda…",busy:false,denied:false};
  const view=chatView;
  paintChats(view);
  return refreshChats(view).catch(e=>chatRequestFailed(view,e));
}
