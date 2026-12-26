"use strict";
// Sotuvchining oʻz Telegramidagi suhbat: Oisha maslahati, bitimga ulash va uzish. Bu yerdan xabar yuborilmaydi.
const adviceNodes=new Map();
function smallButton(text,action){
  const button=el("button",text,"chat-older");button.type="button";button.onclick=()=>action(button);return button;
}
function adviceRows(result){
  const rows=[["Tahlil",result.analysis],["Keyingi qadam",result.step],["Tayyor javob",result.reply || result.held]]
    .map(([title,text])=>{const row=el("p",undefined,"chat-text");row.append(el("strong",title+": "),el("span",text));return row;});
  if(result.reply)rows.push(smallButton("Javobni nusxalash",async button=>{
    try{await navigator.clipboard.writeText(result.reply);button.textContent="Nusxalandi";}
    catch{button.textContent="Nusxalab boʻlmadi, matnni belgilang";}}));
  return rows;
}
function sellerChatTools(view,chat){
  const path="/leads/"+view.id+"/seller-chats/"+chat.advice, last=chat.messages[chat.messages.length-1]?.id;
  let saved=adviceNodes.get(path);
  if(!saved || saved.last!==last){saved={last,node:el("div",undefined,"chat-advice")};adviceNodes.set(path,saved);}
  const box=el("div",undefined,"chat-tools"), node=saved.node;
  box.append(smallButton("Oishadan maslahat",async button=>{
    button.disabled=true;node.replaceChildren(el("p","Oisha oʻqiyapti…","subtle"));
    try{node.replaceChildren(...adviceRows(await request(path+"/advice",{method:"POST",body:"{}"})));}
    catch(e){node.replaceChildren(el("p",e.message,"subtle"));}
    button.disabled=false;
  }));
  if(chat.mine)box.append(smallButton("Bu mijoz emas",async button=>{
    if(!confirm("Suhbat bitimdan uziladi va saqlangan xabarlari oʻchiriladi. Davom etilsinmi?"))return;
    button.disabled=true;
    try{await request(path+"/forget",{method:"POST",body:"{}"});adviceNodes.delete(path);await refreshChats(view);}
    catch(e){button.disabled=false;button.textContent=e.message;}
  }));
  box.append(node);
  return box;
}
function tieTool(view){
  if(view.tie)return view.tie;
  const box=view.tie=el("div",undefined,"chat-tools"), list=el("div");
  box.append(smallButton("Telegramimdagi suhbatni ulash",async button=>{
    button.disabled=true;
    try{
      const {chats}=await request("/seller-chats/waiting");
      list.replaceChildren(...(chats.length ? chats.map(row=>smallButton((row.name || "Ismsiz")+" · "+time(row.at),async pick=>{
        pick.disabled=true;
        try{await request("/leads/"+view.id+"/seller-chats/tie",{method:"POST",body:JSON.stringify({key:row.key})});
          list.replaceChildren(el("p","Ulandi. Keyingi xabarlar shu yerda chiqadi.","subtle"));await refreshChats(view);}
        catch(e){pick.disabled=false;pick.textContent=e.message;}
      })) : [el("p","Ulanmagan suhbat yoʻq. Mijoz yozganda shu yerda chiqadi.","subtle")]));
    }catch(e){list.replaceChildren(el("p",e.message,"subtle"));}
    button.disabled=false;
  }),list);
  return box;
}
