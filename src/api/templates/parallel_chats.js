"use strict";
// Bitim kartasidagi yozishma: har bir suhbat alohida, eng yangi xabar pastda.
let chatView=null;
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
  button.disabled=true;
  try{
    const page=(chat.page || 1)+1, next=await request("/leads/"+view.id+"/chats/"+chat.id+"?page="+page);
    if(view!==chatView)return;
    if(next.problem)throw Error(next.problem);
    chat.page=page;chat.more=next.more;chat.messages=mergeChat(chat.messages,next.messages);
    paintChats(view);
  }catch(e){if(view===chatView){button.disabled=false;button.textContent=e.message;}}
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
  const before=JSON.stringify([view.chats,view.unclear,view.note]);
  let result, failure;
  try{result=await request("/leads/"+view.id+"/chats");}catch(e){failure=e;}
  if(view!==chatView || view.version!==detailVersion)return;
  if(result){
    const old=new Map(view.chats.map(c=>[c.id,c]));
    view.chats=result.chats.map(c=>{
      const was=old.get(c.id);
      return was ? {...c,messages:mergeChat(was.messages,c.messages),page:was.page,more:was.page?was.more:c.more} : c;});
    view.unclear=result.unclear;view.note="";
  }else{
    // Ruxsat olingan boʻlsa, eski yozishma ekranda qolmaydi.
    if([401,403,404].includes(failure.status)){view.chats=[];view.unclear=0;}
    view.note=failure.message;
  }
  if(JSON.stringify([view.chats,view.unclear,view.note])!==before){
    const feed=$("feed"), atEnd=feed.scrollHeight-feed.scrollTop-feed.clientHeight<80;
    paintChats(view);
    if(atEnd)scrollFeed();
  }
  watchChats(view);
}
function watchChats(view){
  setTimeout(()=>{
    if(view!==chatView || view.version!==detailVersion || !$("detail").open)return;
    if(document.hidden)watchChats(view);else refreshChats(view);
  },30000);
}
function loadChats(id,version){
  const same=chatView?.id===id ? chatView : null;
  chatView={id,version,chats:same?.chats || [],unclear:same?.unclear || 0,note:same ? "" : "Yozishma yuklanmoqda…"};
  paintChats(chatView);
  return refreshChats(chatView);
}
