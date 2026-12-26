"""Sotuvchi paneli (`/api/seller-panel/`). Faqat oʼqish.

Sotuvchi faqat oʼz panelini koʼradi (amoCRM "Sotuvchi" enum xaritasi orqali,
fail-closed). Egasi va admin uchala panelni koʼradi. Boshqa rollar: 403.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from datetime import datetime
from typing import Any, Dict, List, Optional

import httpx
import requests
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from src.api.crm.lead_create import _amocrm
from src.api.rbac import Permission, Principal, Role, require_any_permission
from src.services.core.airtable_config import (
    airtable_records_page,
    airtable_request_headers,
)
from src.services.core.crm import seller_panel as panel
from src.services.core.crm.amocrm_pipeline_config import (
    SALES_CLOSING_STATUS_ID,
    SALES_CONTACT_STATUS_ID,
    SALES_MEETING_STATUS_ID,
    SALES_NEW_STATUS_ID,
    SALES_PIPELINE_ID,
    SALES_QUALIFICATION_STATUS_ID,
    STATUS_WON,
)
from src.services.core.crm.seller_field import (
    SELLER_FIELD_ID,
    lead_seller_enum,
    seller_enum,
)

router = APIRouter(tags=["seller-panel"])
logger = logging.getLogger(__name__)

STATUS_LOST = 143
_MAX_STAGE_PAGES = 4  # 250 leads a page
_BOARD_STAGES = [
    {"title": "Yangi", "status_id": SALES_NEW_STATUS_ID},
    {"title": "Gaplashdik", "status_id": SALES_CONTACT_STATUS_ID},
    {"title": "Qiziqdi", "status_id": SALES_QUALIFICATION_STATUS_ID},
    {"title": "Uchrashuv", "status_id": SALES_MEETING_STATUS_ID},
    {"title": "Kelishyapmiz", "status_id": SALES_CLOSING_STATUS_ID},
]
_FULL_ACCESS = {Role.OWNER, Role.ADMIN}
_MONTH = re.compile(r"^20\d\d-(0[1-9]|1[0-2])$")


async def _airtable(table: str, fields: List[str]) -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []
    params: Dict[str, Any] = {"pageSize": 100, "returnFieldsByFieldId": "true", "fields[]": fields}
    async with httpx.AsyncClient(timeout=30) as client:
        while True:
            for attempt in range(3):
                response = await client.get(
                    f"https://api.airtable.com/v0/{panel.BASE_ID}/{table}",
                    headers=airtable_request_headers(),
                    params=params,
                )
                if response.status_code != 429 or attempt == 2:
                    break
                await asyncio.sleep(2 ** attempt)
            page, offset = airtable_records_page(response, resource=table)
            records.extend(page)
            if not offset:
                return records
            params["offset"] = offset


async def _amo_get(amocrm, path: str, params: Dict[str, Any]) -> Dict[str, Any]:
    if not getattr(amocrm, "access_token", None):
        amocrm._load_token()
    response = await amocrm._request_with_auth(
        requests.get, f"{amocrm.base_url}{path}", params=params, timeout=30
    )
    if response.status_code == 204:
        return {}
    if response.status_code != 200:
        raise RuntimeError(f"amoCRM HTTP {response.status_code}")
    return response.json()


async def _seller_enums(amocrm) -> Dict[str, int]:
    """amoCRM "Sotuvchi" maydonining enum qiymatlari -> panel kaliti."""
    body = await _amo_get(amocrm, f"/api/v4/leads/custom_fields/{SELLER_FIELD_ID}", {})
    found: Dict[str, int] = {}
    for enum in body.get("enums") or []:
        value = str(enum.get("value") or "").lower()
        for key, seller in panel.SELLERS.items():
            if value.startswith(seller["alias"]):
                found[key] = int(enum["id"])
    return found


async def _pipeline_leads(amocrm, status_id: int, extra: Dict[str, Any]) -> List[Dict[str, Any]]:
    leads: List[Dict[str, Any]] = []
    for page in range(1, _MAX_STAGE_PAGES + 1):
        body = await _amo_get(amocrm, "/api/v4/leads", {
            "filter[statuses][0][pipeline_id]": SALES_PIPELINE_ID,
            "filter[statuses][0][status_id]": status_id,
            "limit": 250,
            "page": page,
            **extra,
        })
        leads.extend(body.get("_embedded", {}).get("leads", []))
        if not (body.get("_links") or {}).get("next"):
            return leads
    raise RuntimeError("bitta bosqichda sahifalar chegarasidan koʼp lid, natija toʼliq emas")


_AIRTABLE_TTL = 60
_airtable_cache: Dict[str, Any] = {"at": 0.0, "data": None}
_airtable_lock = asyncio.Lock()


async def _load_airtable():
    """Bir vaqtdagi soʼrovlar bitta oʼqishni boʼlishadi (Airtable limiti)."""
    async with _airtable_lock:
        if _airtable_cache["data"] is None or time.monotonic() - _airtable_cache["at"] > _AIRTABLE_TTL:
            data = await asyncio.gather(
                _airtable(panel.PROJECTS_TABLE, panel.PROJECT_FIELDS),
                _airtable(panel.TX_TABLE, panel.TX_FIELDS),
            )
            _airtable_cache.update(at=time.monotonic(), data=data)
        return _airtable_cache["data"]


async def _load_calls(month: str) -> List[Dict[str, Any]]:
    from scripts.daily_sales_calls_report import fetch_calls

    email, key = os.getenv("MOIZVONKI_EMAIL", ""), os.getenv("MOIZVONKI_API_KEY", "")
    if not email or not key:
        raise RuntimeError("Moizvonki sozlanmagan")
    start, end = panel.month_bounds(month)
    return await asyncio.to_thread(
        fetch_calls, email, key, int(start.timestamp()), int(end.timestamp()) - 1,
        os.getenv("MOIZVONKI_DOMAIN", ""), time.monotonic() + 80,
    )


async def _load_leads(amocrm, month: str):
    start, end = (int(d.timestamp()) for d in panel.month_bounds(month))
    if not getattr(amocrm, "access_token", None):
        amocrm._load_token()
    stages = await asyncio.gather(
        *(_pipeline_leads(amocrm, s["status_id"], {}) for s in _BOARD_STAGES)
    )
    in_month = {"filter[closed_at][from]": start, "filter[closed_at][to]": end - 1}
    won, lost = await asyncio.gather(
        _pipeline_leads(amocrm, STATUS_WON, in_month),
        _pipeline_leads(amocrm, STATUS_LOST, in_month),
    )
    return panel.split_leads([lead for stage in stages for lead in stage], won + lost)


async def _safe(name: str, coro):
    """(maʼlumot, xato). Xato nolga aylantirilmaydi."""
    try:
        return await asyncio.wait_for(coro, timeout=90), None
    except Exception as exc:  # har bir manba mustaqil
        logger.warning("[seller-panel] %s oʼqilmadi: %s", name, type(exc).__name__)
        return None, f"{name} oʼqilmadi ({type(exc).__name__})"


async def _own_key(principal: Principal, enums: Optional[Dict[str, int]]) -> str:
    own = seller_enum(principal)
    for key, value in (enums or {}).items():
        if value == own:
            return key
    raise HTTPException(status_code=403, detail="Sotuvchi akkaunti panelga bogʼlanmagan")


@router.get("/api/seller-panel/", response_class=HTMLResponse)
async def seller_panel_page(request: Request):
    if not request.cookies.get("oisha_token"):
        return RedirectResponse(url="/api/auth/telegram/login?next=/api/seller-panel/")
    return HTMLResponse(_PAGE)


@router.get("/api/seller-panel/data")
async def seller_panel_data(
    month: str = "",
    seller: str = "",
    principal: Principal = require_any_permission(
        Permission.LEAD_READ_ALL, Permission.LEAD_READ_ASSIGNED
    ),
):
    full = principal.role in _FULL_ACCESS
    if not full and principal.role is not Role.SELLER:
        raise HTTPException(status_code=403, detail="Moliyaviy panelga ruxsat yoʼq")
    month = month or datetime.now(panel.TASHKENT).strftime("%Y-%m")
    if not _MONTH.match(month):
        raise HTTPException(status_code=422, detail="Oy formati: YYYY-MM")

    amocrm, amo_error = None, None
    try:
        amocrm = _amocrm()
    except HTTPException:
        amo_error = "amoCRM ulanmagan"
    enums = None
    if amocrm is not None:
        enums, amo_error = await _safe("amoCRM", _seller_enums(amocrm))

    if full:
        keys = [seller] if seller in panel.SELLERS else list(panel.SELLERS)
    elif enums is None:
        # Kimligini aniqlamasdan hech kimning moliyasi koʼrsatilmaydi.
        raise HTTPException(status_code=503, detail="amoCRM oʼqilmadi: sotuvchi aniqlanmadi, keyinroq urining")
    else:
        keys = [await _own_key(principal, enums)]

    leads_task = (
        _safe("amoCRM", _load_leads(amocrm, month)) if enums is not None
        else asyncio.sleep(0, result=(None, amo_error))
    )
    (airtable, air_error), (calls, call_error), (leads, lead_error) = await asyncio.gather(
        _safe("Airtable", _load_airtable()),
        _safe("Moizvonki", _load_calls(month)),
        leads_task,
    )

    now_ts = int(datetime.now(panel.TASHKENT).timestamp())
    stages = {s["status_id"]: s["title"] for s in _BOARD_STAGES}
    sellers = []
    for key in keys:
        info = panel.SELLERS[key]
        item: Dict[str, Any] = {"key": key, "name": info["name"]}
        if airtable is not None:
            projects, transactions = airtable
            by_month = panel.revenue_by_month(transactions, projects, info["jamoa"])
            revenue = by_month.get(month, 0.0)
            prev = by_month.get(panel.previous_month(month), 0.0)
            item["revenue"] = {
                "month": revenue, "previous": prev, **panel.bonus_for(revenue),
                "below_two_months": revenue < panel.MIN_REVENUE and prev < panel.MIN_REVENUE,
            }
            item["projects"] = panel.project_summary(projects, info["jamoa"], month)
            item["unlinked"] = panel.unlinked_projects(transactions, projects, info["jamoa"], month)
        if calls is not None:
            item["calls"] = panel.call_summary(calls, info["email"])
        if leads is not None and key in enums:
            item["leads"] = panel.lead_summary(
                leads[0], leads[1], enums[key], stages, now_ts, lead_seller_enum, STATUS_WON
            )
        sellers.append(item)

    errors = [e for e in (air_error, call_error, lead_error) if e]
    if leads is not None:
        errors += [f"amoCRMʼda «{panel.SELLERS[k]['name']}» qiymati topilmadi" for k in keys if k not in enums]
    return {
        "month": month,
        "current_month": month == datetime.now(panel.TASHKENT).strftime("%Y-%m"),
        "full": full,
        "sellers": sellers,
        "errors": errors,
        "unassigned_unpriced": (
            panel.unassigned_unpriced(airtable[0]) if full and airtable is not None else None
        ),
        "goals": {
            "min_revenue": panel.MIN_REVENUE, "fix": panel.FIX, "work_days": panel.WORK_DAYS,
            "daily_answered": panel.DAILY_ANSWERED, "daily_minutes": panel.DAILY_TALK_MIN,
            "call_bonus": panel.CALL_BONUS, "offer_url": panel.OFFER_URL,
        },
    }


_PAGE = """<!doctype html>
<html lang="uz"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Sotuvchi paneli</title>
<style>
:root{--bg:#f6f7f9;--card:#fff;--ink:#111;--muted:#666;--line:#e3e5e8;--blue:#2563eb;--warn:#b45309}
@media (prefers-color-scheme:dark){:root{--bg:#111315;--card:#1c1f22;--ink:#f2f2f2;--muted:#a0a4a8;--line:#2d3135;--warn:#fbbf24}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.45 system-ui,sans-serif}
header,main{max-width:1100px;margin:0 auto;padding:16px}header{display:flex;gap:12px;flex-wrap:wrap;align-items:center}
h1{font-size:22px;margin:0;flex:1}h2{margin:24px 0 8px}h3{font-size:16px;margin:0 0 8px}
select,input{font:inherit;padding:8px;border-radius:8px;border:1px solid var(--line);background:var(--card);color:var(--ink)}
.grid{display:grid;gap:12px;grid-template-columns:repeat(auto-fit,minmax(300px,1fr))}
section{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:14px;overflow-x:auto}
.big{font-size:28px;font-weight:700}.muted,.src{color:var(--muted)}.src{font-size:12px;margin:10px 0 0}
.warn{color:var(--warn);font-weight:600}progress{width:100%;height:10px}
table{width:100%;border-collapse:collapse;font-size:14px}td,th{padding:4px 6px;border-bottom:1px solid var(--line);text-align:left}
</style></head><body>
<header><h1>Sotuvchi paneli</h1><a href="/api/crm/parallel/console">Mijozlarim (CRM)</a><select id="who" hidden></select><input id="month" type="month"></header>
<main id="root"><p>Yuklanmoqda…</p></main>
<script>
const $=id=>document.getElementById(id);
const money=n=>n==null?"nomaʼlum":Math.round(n).toLocaleString("ru-RU")+" soʻm";
function el(tag,text,cls){const e=document.createElement(tag);if(text!=null)e.textContent=text;if(cls)e.className=cls;return e}
function card(title,source,fill){const s=el("section");s.append(el("h3",title));fill(s);s.append(el("p","Manba: "+source,"src"));return s}
function line(s,k,v,cls){const p=el("p",null,cls);p.append(el("span",k+": ","muted"),el("b",v));p.style.margin="4px 0";s.append(p)}
function bar(s,v,max){const p=el("progress");p.max=max;p.value=Math.min(v,max);s.append(p)}
function table(s,head,rows){if(!rows.length){s.append(el("p","Yoʻq","muted"));return}const t=el("table");
 [head,...rows].forEach((r,i)=>{const tr=el("tr");r.forEach(c=>tr.append(el(i?"td":"th",c)));t.append(tr)});s.append(t)}
function missing(title,source){return card(title,source,s=>s.append(el("p","Maʼlumot oʻqilmadi","warn")))}
function render(d){const g=d.goals,root=$("root");root.replaceChildren();
 d.errors.forEach(e=>root.append(el("p","⚠ "+e,"warn")));
 d.sellers.forEach(x=>{root.append(el("h2",x.name));const grid=el("div",null,"grid");root.append(grid);
  const r=x.revenue,p=x.projects,c=x.calls,l=x.leads,airSrc="Airtable → Tranzaksiyalar, «Xizmat tushumi UZS»";
  grid.append(r?card("Real tushum (asosiy KPI)",airSrc+"; sotuvchi tranzaksiyadan, boʻsh boʻlsa loyihadan",s=>{
    s.append(el("div",money(r.month),"big"));bar(s,r.month,g.min_revenue);
    line(s,"Minimal chegara",money(g.min_revenue));line(s,"Oʻtgan oy",money(r.previous));
    line(s,"Sotuv bonusi",money(r.bonus)+(r.tier==null?" (30 mln dan past: tushumdan 3%)":""));
    if(r.next)line(s,"Keyingi pogʻona",money(r.next.revenue)+" (yana "+money(r.next.left)+", bonus "+money(r.next.bonus)+")");
    line(s,"FIX",money(g.fix));
    if(r.below_two_months)s.append(el("p",(d.current_month?"Joriy oy tugamagan. ":"")+"Ikki oy ketma-ket 30 mln dan past: sahifa qoidasi boʻyicha hamkorlik xavfda","warn"))
  }):missing("Real tushum",airSrc));
  const callSrc="Moizvonki calls.list ("+x.name+" akkaunti); noyob javob bergan raqamlar";
  grid.append(c?card("Qoʻngʻiroq KPI ("+g.work_days+" ish kuni)",callSrc,s=>{
    line(s,"Javob bergan mijozlar",c.answered+" / "+g.daily_answered*g.work_days);
    line(s,"Kunlik "+g.daily_answered+" ta bajarilgan kun",c.answered_days+" / "+g.work_days);bar(s,c.answered_days,g.work_days);
    line(s,"Suhbat daqiqasi",c.minutes+" / "+g.daily_minutes*g.work_days);
    line(s,"Kunlik "+g.daily_minutes+" daqiqa bajarilgan kun",c.talk_days+" / "+g.work_days);bar(s,c.talk_days,g.work_days);
    line(s,"Qoʻngʻiroq bonusi",money(c.answered_bonus+c.talk_bonus)+" / "+money(2*g.call_bonus));
    line(s,"Jami qoʻngʻiroq",String(c.calls));
    const det=el("details");det.append(el("summary","Kunma-kun"));table(det,["Kun","Javob bergan","Daqiqa"],c.days.map(v=>[v.day,String(v.answered),String(v.minutes)]));s.append(det)
  }):missing("Qoʻngʻiroq KPI",callSrc));
  const amoSrc="amoCRM «Sotuv» voronkasi, «Sotuvchi» maydoni (hamma bitta userda, «Masʼul» ishlatilmadi)";
  grid.append(l?card("Lidlar",amoSrc,s=>{
    line(s,"Ochiq lidlar (hozir)",String(l.open));Object.entries(l.by_stage).forEach(([k,v])=>line(s,"— "+k,String(v)));
    line(s,"Keyingi vazifasi yoʻq",String(l.no_task),l.no_task?"warn":"");
    line(s,"Vazifasi muddati oʻtgan",String(l.overdue),l.overdue?"warn":"");
    line(s,"Shu oyda sotildi / rad etildi",l.won+" / "+l.lost);
    line(s,"Savdoga konversiya (yopilganlardan)",l.win_rate==null?"yopilgan lid yoʻq":l.win_rate+"%")
  }):missing("Lidlar",amoSrc));
  const prSrc="Airtable → Loyihalar, «Sotuvchi» maydoni";
  if(!p){grid.append(missing("Sotuv va qarz",prSrc));return}
  grid.append(card("Sotuv summasi va tushgan pul",prSrc+"; oy «Start sana» boʻyicha. Tushgan pul loyihadagi «Jami toʻlangan», real tushum KPIʼdan farq qilishi mumkin",s=>{
    line(s,"Shu oy sotuv summasi",money(p.sales_month)+" ("+p.sales_month_count+" loyiha, "+p.sales_month_unpriced+" tasida narx yoʻq)");
    line(s,"Jami sotuv summasi",money(p.sales_all)+" ("+p.count+" loyiha)");
    line(s,"Loyihalar boʻyicha tushgan pul (jami)",money(p.paid_all));
    if(p.price_unknown||p.paid_unknown||p.debt_unknown)s.append(el("p","Jami toʻliq emas: summasi nomaʼlum loyihalar — narx "+p.price_unknown+", tushgan "+p.paid_unknown+", qarz "+p.debt_unknown,"warn"));
    if(p.shared.length)s.append(el("p","Bir nechta sotuvchili loyiha jamiga qoʻshilmagan: "+p.shared.join(", "),"warn"));
    if(p.no_start_date)line(s,"Start sanasi yoʻq loyiha",String(p.no_start_date),"warn");
    if(!p.count)s.append(el("p","Loyihalarda bu sotuvchi yozilmagan: nol sotuv degani emas","warn"))}));
  grid.append(card("Mijozlar qarzi: "+money(p.debt_all),prSrc+", «Qoldiq toʻlov (UZS)». Egasi tasdiqlamagan; narxsiz loyihalar kirmagan",s=>
    table(s,["Loyiha","Qoldiq","Holat"],p.debtors.map(v=>[v.name,money(v.debt),v.debt_class||v.stage]))));
  grid.append(card("Kelishilgan narxi boʻsh: "+p.unpriced.length,prSrc+", «Kelishilgan narx»",s=>
    table(s,["Loyiha","Bosqich","Tushgan"],p.unpriced.map(v=>[v.name,v.stage,money(v.paid)]))));
  const u=x.unlinked;if(u&&u.count)grid.append(card("Loyihasida sotuvchi yozilmagan: "+u.count,"Airtable: tranzaksiyada sotuvchi bor, loyihada yoʻq. Yuqoridagi sotuv va qarzga qoʻshilmagan",s=>
    table(s,["Loyiha","Narx","Tushgan","Qoldiq"],[...u.debtors,...u.unpriced].filter((v,i,a)=>a.indexOf(v)===i).map(v=>[v.name,money(v.price),money(v.paid),money(v.debt)]).concat([["Jami ("+u.count+" loyiha)",money(u.sales_all),money(u.paid_all),money(u.debt_all)]]))));
 });
 const o=d.unassigned_unpriced;if(o&&!$("who").value)root.append(card("Narxi boʻsh, uch sotuvchidan hech biri yozilmagan: "+o.length,"Airtable → Loyihalar",s=>table(s,["Loyiha"],o.map(n=>[n]))));
 root.append(card("Hozircha oʻlchanmaydi","sahifadagi KPI, lekin ishonchli manba ulanmagan",s=>
  table(s,["Koʻrsatkich","Nima yetishmaydi"],[["Uchrashuvga konversiya","bosqich tarixi yigʻilmaydi"],["Leadlarga ishlov berish tezligi","birinchi javob vaqti ulanmagan"],["CRM yuritish sifati","mezon belgilanmagan"],["25 ish kuni jadvali","davomat bilan bogʻlanmagan: bajarilgan kunlar sanaladi"]])));
 const a=el("a","Maqsadlar: Notion «Sotuv menejeri — Job Offer»");a.href=g.offer_url;a.target="_blank";a.rel="noopener";root.append(a)}
let seq=0;
async function load(){const n=++seq;$("root").replaceChildren(el("p","Yuklanmoqda…"));
 const q=new URLSearchParams({month:$("month").value,seller:$("who").value});
 const res=await fetch("/api/seller-panel/data?"+q,{credentials:"same-origin"});
 if(res.status===401){location.href="/api/auth/telegram/login?next=/api/seller-panel/";return}
 const d=await res.json().catch(()=>({}));if(n!==seq)return;
 if(!res.ok){$("root").replaceChildren(el("p",typeof d.detail==="string"?d.detail:"Xatolik","warn"));return}
 $("month").value=d.month;
 const who=$("who");if(d.full&&who.hidden){who.add(new Option("Hamma sotuvchi",""));d.sellers.forEach(s=>who.add(new Option(s.name,s.key)));who.hidden=false}
 render(d)}
$("month").onchange=load;$("who").onchange=load;load();
</script></body></html>"""
