"""Boshqaruv paneli — sof hisob-kitob funksiyalari va maydon konstantalari."""
from __future__ import annotations

import calendar
from collections import defaultdict
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Tuple

from src.services.core.crm import sales_rnp
from src.services.core.crm.stage_sla import (
    ST_MEETING_AGREED,
    ST_MEETING_DONE,
    ST_PROPOSAL,
    ST_TALK,
    _field_value,
    _int,
)

LEAD_SOURCE_FIELD = 1034663
ST_WON = 142
OK, MISSING = "✅ Bor", "⚠️ Maʼlumot yoʻq"

# Airtable moliya maydonlari (ID — nom oʻzgarsa ham ishlaydi)
TX = "tblrqxqIzyrvg7XpQ"
TX_TURI, TX_MONTH, TX_SERVICE = sales_rnp.FIN_TURI, sales_rnp.FIN_MONTH, sales_rnp.FIN_NET
TX_SELLER = sales_rnp.FIN_SELLER
TX_PNL_REV = "fldK6Dk4fLz7bUWZm"
TX_PNL_EXP = "fldVKIsijmFXFKmBb"
TX_CAC = "fldxjDOl964Fhl29H"
TX_PAID_ADS = "fldr9Wb6bhdOEsYmg"
TX_PROJECT = "fldaeKPD8tJsfELh0"
TX_CLIENT_CHANNEL = "fldrizTmk3PPMDW2f"
PRJ = "tblJbUobSlygSwYAI"
PRJ_START, PRJ_CLIENT, PRJ_LEFT, PRJ_PAID, PRJ_STAGE = (
    "fldiT4RhLgJJPqRdW", "fldKNqaNm0fvB7jp2", "fldyxjBVYlz2F08RZ", "fld5OMiAzUnbJWg0y", "fldfyUjRLfqiRVTCN",
)
ACC = "tbl4AYh7E1tirgyqA"
ACC_NAME, ACC_BAL, ACC_ACTIVE, ACC_CHECK = "fldSfxA2OS18WKKFL", "fldLnq4ssWFB1Wuw4", "fld0PoctgzzDYUpqX", "fldBXCN6HrsXQM4FN"
STOPPED = {"Toʻxtatilgan", "To\x27xtatilgan", "Vaqtinchalik toʻxtatilgan", "Vaqtinchalik to\x27xtatilgan"}

SRC_AT = "Airtable moliya"
SRC_AMO = "amoCRM (Sotuv Boʻlimi)"

QUALIFIED = {ST_TALK, ST_MEETING_AGREED, ST_MEETING_DONE, ST_PROPOSAL, ST_WON}
MEETING_PLUS = {ST_MEETING_DONE, ST_PROPOSAL, ST_WON}


def prev_month(month: str) -> str:
    y, m = int(month[:4]), int(month[5:7])
    return f"{y - 1}-12" if m == 1 else f"{y}-{m - 1:02d}"


def _num(v: Any) -> float:
    if isinstance(v, list):
        return sum(_num(x) for x in v)
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    try:
        return float(str(v).replace(" ", "").replace(",", "."))
    except (TypeError, ValueError):
        return 0.0


def _name(v: Any) -> str:
    if isinstance(v, dict):
        return str(v.get("name") or "")
    if isinstance(v, list):
        return ", ".join(_name(x) for x in v)
    return str(v or "")


def _ids(v: Any) -> List[str]:
    return [str(x.get("id") if isinstance(x, dict) else x) for x in (v or []) if x]


def metric(dept: str, key: str, title: str, cur: Optional[float], prev: Optional[float], unit: str,
           source: str, reason: str = "", order: int = 0) -> Dict[str, Any]:
    return {"dept": dept, "key": key, "title": title, "cur": cur, "prev": prev, "unit": unit,
            "source": source, "reason": reason, "order": order}


def _div(a: float, b: float) -> Optional[float]:
    return a / b if b else None


def _pct(a: float, b: float) -> Optional[float]:
    return round(a / b * 100, 1) if b else None


def _avg(xs: List[float]) -> Optional[float]:
    return round(sum(xs) / len(xs), 1) if xs else None


def _days_in_month(now: datetime) -> int:
    return calendar.monthrange(now.year, now.month)[1]


def change(cur: Optional[float], prev: Optional[float]) -> Optional[float]:
    if cur is None or prev is None or prev == 0:
        return None
    return round((cur - prev) / abs(prev), 4)


def finance_by_month(txs: Iterable[Dict[str, Any]], months: Tuple[str, str]) -> Dict[str, Dict[str, Any]]:
    out = {m: {"revenue": 0.0, "pnl_rev": 0.0, "pnl_exp": 0.0, "cac": 0.0, "ads": 0.0, "ad_revenue": 0.0,
               "unlinked_seller": 0.0, "unlinked_seller_n": 0, "no_project_n": 0, "projects": set(),
               "seller_rev": defaultdict(float)} for m in months}
    for rec in txs:
        f = rec.get("fields") or {}
        m = str(f.get(TX_MONTH) or "")
        if m not in out:
            continue
        row = out[m]
        row["pnl_rev"] += _num(f.get(TX_PNL_REV))
        row["pnl_exp"] += abs(_num(f.get(TX_PNL_EXP)))
        row["cac"] += abs(_num(f.get(TX_CAC)))
        row["ads"] += abs(_num(f.get(TX_PAID_ADS)))
        if _name(f.get(TX_TURI)) != "Kirim":
            continue
        rev = _num(f.get(TX_SERVICE))
        if rev <= 0:
            continue
        row["revenue"] += rev
        if "Meta Ads" in _name(f.get(TX_CLIENT_CHANNEL)):
            row["ad_revenue"] += rev
        projects = _ids(f.get(TX_PROJECT))
        if projects:
            row["projects"].update(projects)
        else:
            row["no_project_n"] += 1
        slug = next((sales_rnp.FIN_SELLER_SLUG.get(r) for r in _ids(f.get(TX_SELLER)) if r in sales_rnp.FIN_SELLER_SLUG), None)
        if slug:
            row["seller_rev"][slug] += rev
        else:
            row["unlinked_seller"] += rev
            row["unlinked_seller_n"] += 1
    return out


def clients_by_month(projects: Iterable[Dict[str, Any]], months: Tuple[str, str]) -> Dict[str, Dict[str, int]]:
    """Loyiha start sanasi boʻyicha: yangi mijoz va takroriy loyiha soni."""
    by_client: Dict[str, List[str]] = defaultdict(list)
    no_client = {m: 0 for m in months}
    for rec in projects:
        f = rec.get("fields") or {}
        start = str(f.get(PRJ_START) or "")[:7]
        if not start or _name(f.get(PRJ_STAGE)) in STOPPED:
            continue
        clients = _ids(f.get(PRJ_CLIENT))
        if not clients:
            if start in no_client:
                no_client[start] += 1
            continue
        by_client[clients[0]].append(start)
    latest = max((s for starts in by_client.values() for s in starts), default="")
    out = {m: {"new": 0, "repeat": 0, "total": 0, "no_client": no_client[m], "latest": latest} for m in months}
    for starts in by_client.values():
        starts.sort()
        for i, s in enumerate(starts):
            if s in out:
                out[s]["total"] += 1
                out[s]["new" if i == 0 else "repeat"] += 1
    return out


def receivables(projects: Iterable[Dict[str, Any]]) -> Tuple[float, int]:
    total, n = 0.0, 0
    for rec in projects:
        f = rec.get("fields") or {}
        left, paid = _num(f.get(PRJ_LEFT)), _num(f.get(PRJ_PAID))
        if left > 0 and paid > 0 and _name(f.get(PRJ_STAGE)) not in STOPPED:
            total += left
            n += 1
    return total, n


def cash(accounts: Iterable[Dict[str, Any]]) -> Tuple[float, List[str]]:
    total, flagged = 0.0, []
    for rec in accounts:
        f = rec.get("fields") or {}
        if not f.get(ACC_ACTIVE):
            continue
        total += _num(f.get(ACC_BAL))
        chk = _name(f.get(ACC_CHECK))
        if chk and chk.lower() not in {"ok", "yoʻq", "yo\x27q", "false", "0", "✅"} and not chk.startswith("✅"):
            flagged.append(_name(f.get(ACC_NAME)))
    return total, flagged


def crm_by_month(leads: Iterable[Dict[str, Any]], won: Iterable[Dict[str, Any]],
                 bounds: Dict[str, Tuple[int, int]]) -> Dict[str, Dict[str, Any]]:
    out = {m: {"leads": 0, "qualified": 0, "meetings": 0, "won_from_leads": 0, "sources": defaultdict(int),
               "ad_qualified": 0, "won": 0, "cycle_days": [], "zero_price": 0, "no_source": 0} for m in bounds}

    def month_of(ts: int) -> Optional[str]:
        return next((m for m, (a, b) in bounds.items() if a <= ts < b), None)

    for ld in leads:
        m = month_of(_int(ld.get("created_at")))
        if not m:
            continue
        row = out[m]
        st = _int(ld.get("status_id"))
        src = _name(_field_value(ld, LEAD_SOURCE_FIELD)) or "Belgilanmagan"
        if src == "Belgilanmagan":
            row["no_source"] += 1
        row["leads"] += 1
        row["sources"][src] += 1
        if st in QUALIFIED:
            row["qualified"] += 1
            if "reklama" in src.lower() or "ads" in src.lower() or "target" in src.lower():
                row["ad_qualified"] += 1
        if st in MEETING_PLUS:
            row["meetings"] += 1
        if st == ST_WON:
            row["won_from_leads"] += 1
    for ld in won:
        m = month_of(_int(ld.get("closed_at")))
        if not m:
            continue
        row = out[m]
        row["won"] += 1
        if _int(ld.get("price")) <= 0:
            row["zero_price"] += 1
        created, closed = _int(ld.get("created_at")), _int(ld.get("closed_at"))
        if created and closed >= created:
            row["cycle_days"].append((closed - created) / 86400)
    return out


def fix_list(ms: List[Dict[str, Any]], fin: Dict[str, Any], crm: Optional[Dict[str, Any]], month: str) -> List[str]:
    out = [f"{m['dept']} · {m['title']}: {m['reason']}" for m in ms if m["cur"] is None and m["reason"]]
    c = fin.get(month) or {}
    if c.get("unlinked_seller_n"):
        out.append(f"Moliya: {c['unlinked_seller_n']} ta kirim ({c['unlinked_seller'] / 1e6:.1f} mln) sotuvchiga bogʻlanmagan")
    if c.get("no_project_n"):
        out.append(f"Moliya: {c['no_project_n']} ta kirim loyihaga bogʻlanmagan")
    if crm:
        cc = crm[month]
        if cc["zero_price"]:
            out.append(f"amoCRM: {cc['zero_price']} ta yutilgan bitimda narx 0")
        if cc["no_source"]:
            out.append(f"amoCRM: {cc['no_source']} ta lidda Lid manbasi toʻldirilmagan")
    out.append("amoCRM: \"Suhbat\" bosqichi qoʻngʻiroq emas — haqiqiy qoʻngʻiroqlar MoiZvonki/call_analyses da")
    out.append("amoCRM: asoschi raqami orqali kelgan lidlarda shaxsiy/taksi/bank qoʻngʻiroqlari bor — lid sonini oshiradi")
    return out
