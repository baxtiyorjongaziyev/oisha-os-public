"use strict";
// Kartadagi kontaktlar: ism va raqamni tuzatish, bitimga yana bir kontakt qoʻshish.
let contactButtons=[];
function lockContacts(locked){for(const node of contactButtons)node.disabled=locked;}
function phoneRow(number){
  const row=fieldRow({name:"Telefon",value:""}), dial=String(number).replace(/[^\d+]/g,"");
  if(!dial)return fieldRow({name:"Telefon",value:number});
  const link=el("a",number);link.href="tel:"+dial;row.lastChild.append(link);
  return row;
}
function contactInput(label,value,phone){
  const node=el("input");
  node.value=value;node.maxLength=phone?40:255;node.placeholder=label;node.setAttribute("aria-label",label);
  if(phone){node.type="tel";node.autocomplete="off";}
  // Enter butun kartani yuborib yubormasin.
  node.onkeydown=event=>{if(event.key==="Enter")event.preventDefault();};
  return node;
}
function checkNumber(phone,contact){
  return request("/leads/"+selected.id+"/contact-check",{method:"POST",
    body:JSON.stringify({phone,contact_id:contact?.id ?? null})});
}
function contactForm(nodes,label,save){
  const form=el("div",undefined,"task-form"), button=el("button",label,"primary"), status=el("span",undefined,"task-form-status");
  const lead=selected?.id;
  let busy=false;
  button.type="button";status.setAttribute("role","alert");
  button.onclick=async()=>{
    if(busy)return;
    busy=true;status.textContent="";
    try{
      // Kontakt saqlangach karta qayta ochiladi: yozilgan boshqa oʻzgarish yoʻqolmasin.
      if(unsavedCard())throw Error("Avval kartadagi boshqa oʻzgarishni saqlang.");
      const patch=await save(status);
      if(patch && selected?.id===lead && !pendingEdit)await sendEdit(patch);
    }catch(e){
      if([401,403].includes(e.status))return resetConsole();
      status.textContent=e.message;
    }finally{busy=false;}
  };
  contactButtons.push(button,...nodes);
  form.append(...nodes,button,status);
  return form;
}
function contactEditor(contact,shared){
  const stored=phones(contact), name=contactInput("Kontakt ismi",contact.name || "");
  const inputs=stored.map(value=>contactInput("Telefon",value,true)), extra=contactInput("Yana bir raqam","",true);
  let agreed="";
  const form=contactForm([name,...inputs,extra],"Kontaktni saqlash",async()=>{
    const change={}, numbers=[], title=name.value.trim();
    if(!title && contact.name)throw Error("Kontakt ismini yozing.");
    if(title!==(contact.name || "").trim())change.name=title;
    for(const [index,old] of stored.entries()){
      const value=inputs[index].value.trim();
      if(!value)throw Error("Raqamni oʻchirib boʻlmaydi, faqat tuzatish mumkin.");
      if(value!==old.trim())numbers.push({old,new:value});
    }
    if(extra.value.trim())numbers.push({old:null,new:extra.value.trim()});
    if(!numbers.length && !Object.keys(change).length)throw Error("Kontakt oʻzgartirilmadi.");
    const key=JSON.stringify(numbers);
    let used=false;
    for(const item of numbers){
      const found=await checkNumber(item.new,contact);
      item.new=found.phone;
      if(found.state!=="free")used=true;
    }
    if(used && agreed!==key){
      agreed=key;
      throw Error("Bu raqam CRMʼdagi boshqa kontaktda ham bor. Toʻgʻri boʻlsa, saqlash tugmasini yana bosing.");
    }
    if(numbers.length)change.phones=numbers;
    return {contact_update:{id:contact.id,seen_at:contact.updated_at,...change}};
  });
  if(shared)form.prepend(el("p","Bu kontakt yana "+shared+" ta bitimga ulangan. Oʻzgarish ularda ham koʻrinadi.","contact-shared"));
  return form;
}
function contactAdder(){
  const name=contactInput("Ism",""), phone=contactInput("Telefon","",true), offers=el("div",undefined,"contact-offers");
  phone.oninput=()=>offers.replaceChildren();
  const form=contactForm([name,phone],"Tekshirib qoʻshish",async status=>{
    offers.replaceChildren();
    if(!name.value.trim())throw Error("Kontakt ismini yozing.");
    if(!phone.value.trim())throw Error("Telefon raqamini yozing.");
    const typed=phone.value, found=await checkNumber(typed);
    if(phone.value!==typed)return null;
    if(found.state==="here")throw Error("Bu raqam shu bitimdagi kontaktda bor.");
    if(found.state==="blocked")throw Error("Bu raqam CRMʼda boshqa bitimga tegishli. Rahbarga ayting, kontaktni u biriktiradi.");
    if(found.state==="free")return {contact_add:{name:name.value.trim(),phone:found.phone}};
    status.textContent="Bu raqam CRMʼda bor. Yangisi ochilmaydi, mavjudini biriktiring.";
    offers.replaceChildren(...found.contacts.map(contact=>{
      const label=contact.name || "Hech bir bitimga ulanmagan kontakt";
      const button=el("button","Biriktirish: "+label+(contact.deals?" ("+contact.deals+" ta bitimda)":""));
      button.type="button";
      button.onclick=()=>{
        if(pendingEdit)return;
        if(unsavedCard()){status.textContent="Avval kartadagi boshqa oʻzgarishni saqlang.";return;}
        return sendEdit({contact_add:{contact_id:contact.id,phone:found.phone}});
      };
      contactButtons.push(button);
      return button;
    }));
    return null;
  });
  form.append(offers);
  return form;
}
function opener(label,build){
  const box=el("div",undefined,"task-actions"), button=el("button",label), place=el("div");
  button.type="button";
  button.onclick=()=>{
    if(place.children.length){place.replaceChildren();return;}
    const form=build();
    place.replaceChildren(form);
    [...form.children].find(node=>node.focus && node.maxLength)?.focus();
  };
  contactButtons.push(button);
  box.append(button);
  return [box,place];
}
function renderContacts(result){
  contactButtons=[];
  const root=$("contacts");root.replaceChildren();
  for(const c of result.contacts){
    const row=el("div",undefined,"contact");
    row.append(el("strong",c.name || "Kontakt #"+c.id));
    const numbers=phones(c);
    row.append(...(numbers.length?numbers.map(phoneRow):[el("p","Telefon kiritilmagan","subtle")]));
    row.append(...opener("Kontaktni tuzatish",()=>contactEditor(c,result.contact_deals?.[c.id])));
    root.append(row);
  }
  for(const co of result.companies || [])root.append(el("div","Kompaniya: "+(co.name || "#"+co.id),"contact"));
  if(!result.contacts.length && !(result.companies || []).length)root.append(el("p","Kontakt ma’lumoti hali yuklanmagan.","subtle"));
  root.append(...opener("Kontakt qoʻshish",contactAdder));
}
