"""Instagram oqimlari sahifasi HTMLʼi (`/api/chat/instagram-oqimlar`)."""

PAGE = """<!doctype html>
<html lang="uz"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Instagram oqimlari</title>
<style>
:root{--bg:#f4f6f5;--card:#fff;--ink:#14181a;--muted:#6b7378;--line:#e3e7e5;--brand:#2f9e6b;--brand-soft:#e6f4ec;--red:#dc2626}
@media (prefers-color-scheme:dark){:root{--bg:#101314;--card:#1a1e20;--ink:#eef1f0;--muted:#9aa3a7;--line:#2a3033;--brand-soft:#173326}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.45 system-ui,sans-serif}
.wrap{max-width:980px;margin:0 auto;padding:20px 16px 60px}
header{display:flex;align-items:center;gap:12px;margin-bottom:6px}header h1{font-size:22px;margin:0;flex:1}
.sub{color:var(--muted);font-size:13px;margin:0 0 16px}.sub a{color:var(--brand)}
section{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:18px;margin-bottom:14px}
.top{display:flex;gap:10px;align-items:center}.top h2{font-size:17px;margin:0;flex:1}
.kw{display:inline-block;background:var(--brand-soft);border-radius:8px;padding:2px 8px;margin:2px 4px 2px 0;font-weight:600;font-size:13px}
.meta{color:var(--muted);font-size:13px;margin-top:6px}
.g2{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-top:12px}.full{grid-column:1/-1}
label{display:block;font-weight:600;margin-bottom:5px;font-size:14px}.h{color:var(--muted);font-weight:400;font-size:12px}
input[type=text],textarea{width:100%;padding:9px 11px;border:1px solid var(--line);border-radius:10px;background:var(--bg);color:var(--ink);font:inherit}
textarea{resize:vertical;min-height:64px}
.chk{display:flex;gap:8px;align-items:center;font-weight:600}
.btn{border:0;border-radius:10px;padding:9px 15px;font:inherit;font-weight:700;cursor:pointer}
.btn.go{background:var(--brand);color:#fff}.btn.ghost{background:var(--bg);color:var(--ink);border:1px solid var(--line)}.btn.del{background:none;color:var(--red)}
.off{opacity:.55}.row{display:flex;gap:8px;justify-content:flex-end;margin-top:12px}
.note{background:var(--brand-soft);border-radius:10px;padding:10px 12px;font-size:13px;margin-bottom:14px}
#toast{position:fixed;left:50%;bottom:24px;transform:translateX(-50%);background:#111;color:#fff;padding:12px 20px;border-radius:12px;display:none}
@media (max-width:720px){.g2{grid-template-columns:1fr}}
</style></head><body><div class="wrap">
<header><h1>Instagram oqimlari</h1><button class="btn go" id="add">+ Yangi oqim</button></header>
<p class="sub">Izohda kalit soʻz &rarr; DM &rarr; obuna tekshiruvi &rarr; havola. <a href="/api/chat/">Dialoglar</a> · <a href="/api/chat/sozlamalar">Sozlamalar</a></p>
<div class="note">Meta qoidasi: birinchi DM bitta va faqat matn. Obunani tekshirish uchun mijoz avval DMʼga biror narsa yozishi kerak, shuning uchun birinchi DM «tayyor» deb yozishni soʻraydi.</div>
<div id="list"></div></div><div id="toast"></div>
<script>
const $=id=>document.getElementById(id);let DEF={},STATS={};
const TEXTS=[['dm_text','Birinchi DM (izohga javob)','Mijoz «tayyor» deb yozishi kerakligini ayting'],['public_ack','Izohga ochiq javob','Boʻsh boʻlsa yozilmaydi'],
['not_following_text','Obuna boʻlmaganga','Tugmali kartochka, 80 belgigacha'],['material_text','Havola oldidagi matn',''],
['lead_offer_text','Nom tekshiruvi taklifi','Tugmali kartochka, 80 belgigacha'],['lead_name_ask','Nomni soʻrash',''],['lead_niche_ask','Sohani soʻrash',''],
['lead_phone_ask','Telefonni soʻrash',''],['lead_thanks','Telefondan keyin','']];
function toast(t){const e=$('toast');e.textContent=t;e.style.display='block';setTimeout(()=>e.style.display='none',2600)}
async function api(path,method='GET',body){const r=await fetch(path,{method,credentials:'same-origin',headers:{'Content-Type':'application/json'},body:body?JSON.stringify(body):undefined});
const j=await r.json().catch(()=>({}));if(!r.ok)throw new Error(j.detail||('Xato '+r.status));return j}
function esc(s){return String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]))}
function field(f,k,label,hint,area){const v=esc(f[k]??DEF[k]??'');return `<div class="${area?'full':''}"><label>${label} <span class="h">${hint||''}</span></label>`+
(area?`<textarea data-k="${k}">${v}</textarea>`:`<input type="text" data-k="${k}" value="${v}">`)+'</div>'}
function card(f){const id=f.id||'new',s=STATS[f.id]||{};const el=document.createElement('section');el.dataset.id=id;if(f.id&&!f.active)el.classList.add('off');
el.innerHTML=`<div class="top"><h2>${esc(f.name||'Yangi oqim')}</h2><label class="chk"><input type="checkbox" data-k="active" ${f.active!==false?'checked':''}> Faol</label></div>
<div>${(f.keywords||[]).map(k=>`<span class="kw">${esc(k)}</span>`).join('')}</div>
${f.id?`<div class="meta">Izohlar: ${s.comments||0} · javob kutilmoqda: ${(s.await_reply||0)+(s.await_follow||0)} · havola oldi: ${(s.done||0)+(s.lead_name||0)+(s.lead_niche||0)+(s.lead_phone||0)+(s.lead_done||0)} · lid: ${s.lead_done||0}</div>`:''}
${f.id?`<input type="hidden" data-k="updated_at" value="${f.updated_at}">`:''}<div class="g2">${field(f,'name','Nomi','')}${field({keywords:(f.keywords||[]).join(', ')},'keywords','Kalit soʻzlar','vergul bilan: nom, NOM')}
${field(f,'video_code','Video kodi','amoCRMʼda manba, masalan SJ-05')}${field(f,'reel_shortcode','Reel kodi','boʻsh = barcha reellar')}
${field(f,'material_url','Material havolasi','https://...')}${TEXTS.map(([k,l,h])=>field(f,k,l,h,true)).join('')}
<div class="full"><label class="chk"><input type="checkbox" data-k="lead_enabled" ${f.lead_enabled?'checked':''}> Havoladan keyin nom tekshiruvini taklif qilish</label></div>
${field(f,'lead_niches','Soha tugmalari','vergul bilan, 13 tagacha: Kiyim, Kafe, Kosmetika',true)}</div>
<div class="row">${f.id?'<button class="btn del" data-a="del">Oʻchirish</button>':''}<button class="btn go" data-a="save">Saqlash</button></div>`;
el.addEventListener('click',e=>{const a=e.target.dataset.a;if(a==='save')save(el);if(a==='del')del(el)});return el}
function collect(el){const o={};el.querySelectorAll('[data-k]').forEach(i=>o[i.dataset.k]=i.type==='checkbox'?i.checked:i.value);return o}
async function save(el){const id=el.dataset.id;try{await api('/api/chat/instagram-flows'+(id==='new'?'':'/'+id),id==='new'?'POST':'PUT',collect(el));toast('Saqlandi');load()}catch(e){toast(e.message)}}
async function del(el){if(!confirm('Oqim oʻchirilsinmi?'))return;try{await api('/api/chat/instagram-flows/'+el.dataset.id,'DELETE');toast('Oʻchirildi');load()}catch(e){toast(e.message)}}
async function load(){try{const j=await api('/api/chat/instagram-flows');DEF=j.defaults;STATS=j.stats;const L=$('list');L.innerHTML='';
if(!j.flows.length)L.innerHTML='<p class="sub">Hali oqim yoʻq. «Yangi oqim» tugmasini bosing.</p>';j.flows.forEach(f=>L.appendChild(card(f)))}catch(e){toast(e.message)}}
$('add').onclick=()=>{const c=card({active:true,keywords:[]});$('list').prepend(c);c.scrollIntoView({behavior:'smooth'})};
load();
</script></body></html>"""
