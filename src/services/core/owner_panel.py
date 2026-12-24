"""Boshqaruv paneli — boʻlimlar (Moliya, Sotuv, Marketing, Mijoz) va asoschi uchun oylik raqamlar.

Kuniga bir marta (PANEL_HOUR dan keyin):
  * Airtable "Boshqaruv paneli" jadvaliga har koʻrsatkich qatori (upsert): joriy oy, oldingi oy,
    oʻzgarish, manba, holat. Interface sahifalari shu jadvalni boʻlim boʻyicha filtrlaydi.
  * Asoschiga Telegramʼda qisqa xulosa.

Qoida: raqam toʻqilmaydi. Maʼlumot yetishmasa qiymat boʻsh, holat "Maʼlumot yoʻq" va sabab
yoziladi; bunday qatorlar "Tuzatish kerak" roʻyxatiga ham chiqadi.

Moliya yozuvlari faqat oʻqiladi. Yozish faqat panel jadvaliga.
Rejim: OWNER_PANEL_MODE = off | live (default live — xabar faqat asoschiga ketadi).
"""
from __future__ import annotations

import asyncio
import logging
import os
from collections import defaultdict
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import quote

from src.services.core.crm import sales_rnp
from src.services.core.crm.stage_sla import (
    PIPELINE_ID,
    SELLER_NAMES,
    ST_MEETING_AGREED,
    ST_MEETING_DONE,
    ST_PROPOSAL,
    ST_TALK,
    _field_value,
    _int,
)
from src.services.core.crm.staff_address import address_name

logger = logging.getLogger("OwnerPanel")

PANEL_HOUR = 20
PANEL_TABLE = os.getenv("OWNER_PANEL_TABLE") or "Boshqaruv paneli"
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


def get_mode() -> str:
    m = (os.getenv("OWNER_PANEL_MODE") or "live").strip().lower()
    return m if m in {"off", "live"} else "live"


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


# --- hisob-kitob (sof funksiyalar) --------------------------------------------------------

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


def build_metrics(month: str, fin: Dict[str, Dict[str, Any]], cli: Dict[str, Dict[str, int]],
                  crm: Optional[Dict[str, Dict[str, Any]]], recv: Optional[Tuple[float, int]],
                  cash_now: Optional[Tuple[float, List[str]]], targets: Dict[str, float],
                  now: datetime, errors: Dict[str, str]) -> List[Dict[str, Any]]:
    pm = prev_month(month)
    c, p = fin[month], fin[pm]
    ms: List[Dict[str, Any]] = []
    at_err = errors.get("airtable")

    def fin_m(key: str, title: str, cur: float, prev: float, src: str, order: int, reason: str = "") -> None:
        if at_err:
            ms.append(metric("Moliya", key, title, None, None, "soʻm", src, f"Airtable oʻqilmadi: {at_err}", order))
        else:
            ms.append(metric("Moliya", key, title, cur, prev, "soʻm", src, reason, order))

    # Moliya
    fin_m("tushum", "Real tushum (xizmat, bojsiz)", c["revenue"], p["revenue"], f"{SRC_AT}: Tranzaksiyalar → Xizmat tushumi UZS", 1)
    fin_m("xarajat", "Xarajat (P&L tan olingan)", c["pnl_exp"], p["pnl_exp"], f"{SRC_AT}: P&L — Tan olingan xarajat", 2)
    fin_m("foyda", "Sof foyda (P&L daromad − xarajat)", c["pnl_rev"] - c["pnl_exp"], p["pnl_rev"] - p["pnl_exp"],
          f"{SRC_AT}: P&L — Tan olingan daromad/xarajat", 3)
    if recv is None:
        ms.append(metric("Moliya", "debitorlik", "Debitorlik (avans olingan, qoldiq kutilmoqda)", None, None, "soʻm",
                         f"{SRC_AT}: Loyihalar", f"Loyihalar oʻqilmadi: {errors.get('projects', '?')}", 4))
    else:
        ms.append(metric("Moliya", "debitorlik", f"Debitorlik ({recv[1]} ta loyiha)", recv[0], None, "soʻm",
                         f"{SRC_AT}: Loyihalar → Qoldiq toʻlov (UZS), toʻlov boshlangan",
                         "Oldingi oy kesimi saqlanmaydi" + (f"; Loyihalar {cli[month]['latest']} dan beri yangilanmagan — yangi loyihalar qarzi kirmagan"
                                                            if cli[month]["latest"] and cli[month]["latest"] < pm else ""), 4))
    if cash_now is None:
        ms.append(metric("Moliya", "zaxira", "Pul zaxirasi (faol hisoblar)", None, None, "soʻm", f"{SRC_AT}: Hisoblar",
                         f"Hisoblar oʻqilmadi: {errors.get('accounts', '?')}", 5))
    else:
        note = "Oldingi oy kesimi saqlanmaydi"
        if cash_now[1]:
            note += "; qoʻlda nazorat kerak: " + ", ".join(cash_now[1][:5])
        ms.append(metric("Moliya", "zaxira", "Pul zaxirasi (faol hisoblar)", cash_now[0], None, "soʻm",
                         f"{SRC_AT}: Hisoblar → Joriy balans (UZS)", note, 5))

    # Sotuv
    if crm is None:
        reason = f"amoCRM oʻqilmadi: {errors.get('amocrm', '?')}"
        for i, (k, t) in enumerate([("lidlar", "Lidlar soni"), ("lid_uchrashuv", "Lid → uchrashuv"),
                                    ("uchrashuv_tolov", "Uchrashuv → toʻlov"), ("sikl", "Sotuv sikli")], 1):
            ms.append(metric("Sotuv", k, t, None, None, "", SRC_AMO, reason, i))
    else:
        cc, cp = crm[month], crm[pm]
        ms.append(metric("Sotuv", "lidlar", "Lidlar soni (oy ichida yaratilgan)", cc["leads"], cp["leads"], "ta", SRC_AMO, "", 1))
        for j, (src, n) in enumerate(sorted(cc["sources"].items(), key=lambda x: -x[1])[:8]):
            ms.append(metric("Sotuv", f"manba_{src}", f"Lidlar — {src}", n, cp["sources"].get(src, 0), "ta",
                             f"{SRC_AMO}: Lid manbasi maydoni", "", 10 + j))
        conv_note = "Hozirgi bosqich boʻyicha; yopilgan (143) lidlar qaysi bosqichdan ketgani hisobga olinmaydi"
        ms.append(metric("Sotuv", "lid_uchrashuv", "Konversiya: lid → uchrashuv",
                         _pct(cc["meetings"], cc["leads"]), _pct(cp["meetings"], cp["leads"]), "%", SRC_AMO, conv_note, 2))
        ms.append(metric("Sotuv", "uchrashuv_tolov", "Konversiya: uchrashuv → toʻlov",
                         _pct(cc["won_from_leads"], cc["meetings"]), _pct(cp["won_from_leads"], cp["meetings"]), "%",
                         SRC_AMO, conv_note, 3))
        cyc_c, cyc_p = _avg(cc["cycle_days"]), _avg(cp["cycle_days"])
        ms.append(metric("Sotuv", "sikl", "Sotuv sikli (lid yaratilishidan yutilguncha)",
                         cyc_c, cyc_p, "kun", f"{SRC_AMO}: yutilgan (142) bitimlar",
                         "" if cyc_c is not None else "Bu oy yutilgan bitim yoʻq", 4))
    # Oʻrtacha chek — Airtable kirimlari / loyihalar soni
    if at_err:
        ms.append(metric("Sotuv", "chek", "Oʻrtacha chek", None, None, "soʻm", SRC_AT, f"Airtable oʻqilmadi: {at_err}", 5))
    else:
        ac, ap = _div(c["revenue"], len(c["projects"])), _div(p["revenue"], len(p["projects"]))
        reason = "" if ac is not None else "Bu oy loyihaga bogʻlangan kirim yoʻq"
        if c["no_project_n"]:
            reason = (reason + "; " if reason else "") + f"{c['no_project_n']} ta kirim loyihaga bogʻlanmagan — chek oshib koʻrinishi mumkin"
        ms.append(metric("Sotuv", "chek", "Oʻrtacha chek (kirim / toʻlov kelgan loyiha)", ac, ap, "soʻm",
                         f"{SRC_AT}: Xizmat tushumi ÷ loyihalar", reason, 5))
    # Reja va temp har sotuvchi
    days_in = _days_in_month(now)
    for k, (slug, name) in enumerate(SELLER_NAMES.items()):
        rev = c["seller_rev"].get(slug, 0.0)
        plan = float(targets.get(slug) or 0)
        forecast = rev / max(now.day, 1) * days_in
        reason = f"Reja {plan / 1e6:.0f} mln, temp boʻyicha oy oxiri {forecast / 1e6:.1f} mln ({_pct(forecast, plan) or 0:.0f}%)" if plan else "Reja kiritilmagan (crm_sales_targets)"
        if at_err:
            ms.append(metric("Sotuv", f"reja_{slug}", f"{address_name(slug, name)}: tushum / reja", None, None, "soʻm", SRC_AT, f"Airtable oʻqilmadi: {at_err}", 20 + k))
        elif rev == 0 and c["unlinked_seller"] > 0:
            ms.append(metric("Sotuv", f"reja_{slug}", f"{address_name(slug, name)}: tushum / reja", None, p["seller_rev"].get(slug, 0.0), "soʻm",
                             f"{SRC_AT}: Tranzaksiyalar → Sotuvchi",
                             f"0 koʻrinmoqda, lekin {c['unlinked_seller'] / 1e6:.1f} mln kirim sotuvchiga bogʻlanmagan. {reason}", 20 + k))
        else:
            ms.append(metric("Sotuv", f"reja_{slug}", f"{address_name(slug, name)}: tushum / reja", rev, p["seller_rev"].get(slug, 0.0), "soʻm",
                             f"{SRC_AT}: Tranzaksiyalar → Sotuvchi; reja: crm_sales_targets", reason, 20 + k))

    # Marketing
    if at_err:
        for i, (k, t) in enumerate([("reklama", "Reklama xarajati"), ("cac", "CAC"), ("sifatli_lid", "Sifatli lid narxi"), ("romi", "ROMI")], 1):
            ms.append(metric("Marketing", k, t, None, None, "", SRC_AT, f"Airtable oʻqilmadi: {at_err}", i))
    else:
        ms.append(metric("Marketing", "reklama", "Reklama xarajati (Paid Ads)", c["ads"], p["ads"], "soʻm",
                         f"{SRC_AT}: CAC — Paid Ads (UZS)",
                         "" if c["ads"] else "Bu oy Paid Ads klassli chiqim yoʻq (Meta Ads API ulanmagan, faqat moliya yozuvi)", 1))
        nc, np_ = cli[month]["new"], cli[pm]["new"]
        if nc or crm is None:
            den_c, den_p, what, src = nc, np_, "yangi mijoz", "Loyihalar (mijozning 1-loyihasi)"
        else:  # Loyihalar toʻldirilmagan — amoCRM yutilgan bitimlar soni
            den_c, den_p, what, src = crm[month]["won"], crm[pm]["won"], "yutilgan bitim", f"{SRC_AMO} yutilgan (142)"
        cac_c, cac_p = _div(c["cac"], den_c), _div(p["cac"], den_p)
        reason = "" if cac_c is not None else (f"Bu oy {what} yoʻq" if c["cac"] else "CAC xarajati yozilmagan")
        if not nc and crm is not None:
            reason = (reason + "; " if reason else "") + "Yangi mijoz oʻrniga yutilgan bitim soni olindi (takroriylar ham kiradi)"
        ms.append(metric("Marketing", "cac", f"CAC (jalb xarajati ÷ {den_c} {what})", cac_c, cac_p, "soʻm",
                         f"{SRC_AT}: CAC xarajati (UZS) ÷ {src}", reason, 2))
        if crm is None:
            ms.append(metric("Marketing", "sifatli_lid", "Sifatli lid narxi", None, None, "soʻm", SRC_AMO,
                             f"amoCRM oʻqilmadi: {errors.get('amocrm', '?')}", 3))
        else:
            qc, qp = crm[month]["ad_qualified"], crm[pm]["ad_qualified"]
            reason = "" if qc else "Reklama manbali, suhbat bosqichiga yetgan lid yoʻq yoki Lid manbasi toʻldirilmagan"
            ms.append(metric("Marketing", "sifatli_lid", f"Sifatli lid narxi ({qc} ta reklama lidi suhbatga yetgan)",
                             _div(c["ads"], qc) if c["ads"] else None, _div(p["ads"], qp) if p["ads"] else None, "soʻm",
                             f"{SRC_AT} Paid Ads ÷ {SRC_AMO} lidlar", reason or ("" if c["ads"] else "Reklama xarajati 0"), 3))
        romi_c = _pct(c["ad_revenue"] - c["ads"], c["ads"]) if c["ads"] and c["ad_revenue"] else None
        romi_p = _pct(p["ad_revenue"] - p["ads"], p["ads"]) if p["ads"] and p["ad_revenue"] else None
        reason = ("Reklama xarajati 0 — ROMI hisoblanmaydi" if not c["ads"] else
                  "Kirimlarda mijozning Marketing kanali = Meta Ads belgisi yoʻq — reklama tushumi nomaʼlum")
        ms.append(metric("Marketing", "romi", "ROMI (Meta Ads mijozlari tushumi)", romi_c, romi_p, "%",
                         f"{SRC_AT}: Marketing kanali (mijozdan) = Meta Ads", "" if romi_c is not None else reason, 4))

    # Mijoz
    if errors.get("projects"):
        ms.append(metric("Mijoz", "takroriy", "Takroriy sotuv ulushi", None, None, "%", f"{SRC_AT}: Loyihalar",
                         f"Loyihalar oʻqilmadi: {errors['projects']}", 1))
    else:
        tc, tp = cli[month], cli[pm]
        reason = "" if tc["total"] else "Bu oy boshlangan loyiha yoʻq"
        if tc["latest"] and tc["latest"] < pm:
            reason = f"Loyihalar jadvaliga {tc['latest']} dan keyin yangi loyiha kiritilmagan"
        if tc["no_client"]:
            reason = (reason + "; " if reason else "") + f"{tc['no_client']} ta loyihada mijoz bogʻlanmagan"
        ms.append(metric("Mijoz", "takroriy", f"Takroriy sotuv ulushi ({tc['repeat']} / {tc['total']} loyiha)",
                         _pct(tc["repeat"], tc["total"]) if tc["total"] else None, _pct(tp["repeat"], tp["total"]), "%",
                         f"{SRC_AT}: Loyihalar → mijozning 2+ loyihasi", reason, 1))
        stale = tc["latest"] and tc["latest"] < pm
        ms.append(metric("Mijoz", "yangi", "Yangi mijozlar", None if stale else tc["new"], tp["new"], "ta",
                         f"{SRC_AT}: Loyihalar", reason if stale else "", 2))
    ms.append(metric("Mijoz", "upsell", "Upsell ulushi", None, None, "%", "—",
                     "Upsell belgisi yoʻq: loyihada \"upsell\" yoki \"qoʻshimcha xizmat\" maydoni kerak", 3))
    return ms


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


def _pct(a: float, b: float) -> Optional[float]:
    return round(a / b * 100, 1) if b else None


def _avg(xs: List[float]) -> Optional[float]:
    return round(sum(xs) / len(xs), 1) if xs else None


def _days_in_month(now: datetime) -> int:
    import calendar

    return calendar.monthrange(now.year, now.month)[1]


def change(cur: Optional[float], prev: Optional[float]) -> Optional[float]:
    if cur is None or prev is None or prev == 0:
        return None
    return round((cur - prev) / abs(prev), 4)


# --- formatlash ---------------------------------------------------------------------------

def _fmt(v: Optional[float], unit: str) -> str:
    if v is None:
        return "—"
    if unit == "soʻm":
        return f"{v / 1e6:.1f} mln" if abs(v) >= 100_000 else f"{v:,.0f}".replace(",", " ")
    if unit == "%":
        return f"{v:.0f}%"
    if unit == "kun":
        return f"{v:.0f} kun"
    return f"{v:,.0f}".replace(",", " ")


def format_founder(ms: List[Dict[str, Any]], fixes: List[str], month: str, now: datetime) -> str:
    lines = [f"📊 <b>Asoschi paneli — {month}</b> ({now:%d.%m %H:%M})", "<i>qavsda — oldingi oy</i>"]
    for dept in ("Moliya", "Sotuv", "Marketing", "Mijoz"):
        lines.append(f"\n<b>{dept}</b>")
        for m in sorted((x for x in ms if x["dept"] == dept and not x["key"].startswith("manba_")), key=lambda x: x["order"]):
            if m["cur"] is None:
                lines.append(f"• {m['title']}: maʼlumot yoʻq")
                continue
            prev = f" ({_fmt(m['prev'], m['unit'])})" if m["prev"] is not None else ""
            ch = change(m["cur"], m["prev"])
            arrow = "" if ch is None else (" ▲" if ch > 0 else " ▼" if ch < 0 else "")
            lines.append(f"• {m['title']}: <b>{_fmt(m['cur'], m['unit'])}</b>{prev}{arrow}")
    if fixes:
        lines.append(f"\n🛠 <b>Nimani tuzatish kerak</b> ({len(fixes)})")
        lines.extend(f"– {x}" for x in fixes[:8])
    lines.append("\nToʻliq panel va manbalar: Airtable → Boshqaruv paneli")
    return "\n".join(lines)


def airtable_rows(ms: List[Dict[str, Any]], fixes: List[str], month: str, now: datetime) -> List[Dict[str, Any]]:
    rows = []
    for m in ms:
        rows.append({"fields": {
            "Kalit": f"{month}|{m['dept']}|{m['key']}",
            "Oy": month,
            "Boʻlim": m["dept"],
            "Koʻrsatkich": m["title"],
            "Qiymat": m["cur"],
            "Oldingi oy": m["prev"],
            "Oʻzgarish": change(m["cur"], m["prev"]),
            "Birlik": m["unit"],
            "Manba": m["source"],
            "Holat": OK if m["cur"] is not None else MISSING,
            "Izoh": m["reason"],
            "Tartib": m["order"],
            "Yangilandi": now.isoformat(),
        }})
    for i, text in enumerate(fixes, 1):
        rows.append({"fields": {
            "Kalit": f"{month}|Tuzatish|{i:02d}", "Oy": month, "Boʻlim": "Tuzatish kerak",
            "Koʻrsatkich": text[:200], "Holat": MISSING, "Izoh": text, "Tartib": i, "Yangilandi": now.isoformat(),
        }})
    return rows


# --- maʼlumot olish -----------------------------------------------------------------------

async def _at_list(table: str, fields: List[str], formula: Optional[str] = None, pages: int = 30) -> List[Dict[str, Any]]:
    import requests

    from src import config

    key, base = config.AIRTABLE_API_KEY, config.AIRTABLE_BASE_ID
    if not key or not base:
        raise RuntimeError("Airtable sozlanmagan")
    out: List[Dict[str, Any]] = []
    offset: Optional[str] = None
    for _ in range(pages):
        params: List[Tuple[str, Any]] = [("returnFieldsByFieldId", "true"), ("pageSize", 100)] + [("fields[]", f) for f in fields]
        if formula:
            params.append(("filterByFormula", formula))
        if offset:
            params.append(("offset", offset))
        resp = await asyncio.to_thread(requests.get, f"https://api.airtable.com/v0/{base}/{table}",
                                       headers={"Authorization": f"Bearer {key}"}, params=params, timeout=30)
        if getattr(resp, "status_code", 0) != 200:
            raise RuntimeError(f"{table} {getattr(resp, 'status_code', '?')}: {getattr(resp, 'text', '')[:150]}")
        data = resp.json()
        out.extend(data.get("records") or [])
        offset = data.get("offset")
        if not offset:
            break
    return out


async def fetch_crm(amocrm: Any, bounds: Dict[str, Tuple[int, int]]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    from src.services.command_center.daily_closing import _amo_get_paged

    start = min(a for a, _ in bounds.values())
    leads, ok = await _amo_get_paged(amocrm, "/api/v4/leads", [("limit", 250), ("filter[pipeline_id]", PIPELINE_ID),
                                                              ("filter[created_at][from]", start)], "leads", max_pages=40)
    if not ok:
        raise RuntimeError("leads fetch failed")
    won, ok = await _amo_get_paged(amocrm, "/api/v4/leads", [
        ("limit", 250), ("filter[statuses][0][pipeline_id]", PIPELINE_ID),
        ("filter[statuses][0][status_id]", ST_WON), ("filter[closed_at][from]", start)], "leads", max_pages=40)
    if not ok:
        raise RuntimeError("won fetch failed")
    return leads, [ld for ld in won if _int(ld.get("status_id")) == ST_WON]


def month_bounds(now: datetime) -> Dict[str, Tuple[int, int]]:
    cur_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    prev_start = (cur_start.replace(year=cur_start.year - 1, month=12) if cur_start.month == 1
                  else cur_start.replace(month=cur_start.month - 1))
    return {prev_start.strftime("%Y-%m"): (int(prev_start.timestamp()), int(cur_start.timestamp())),
            cur_start.strftime("%Y-%m"): (int(cur_start.timestamp()), 2**40)}


async def collect(amocrm: Any, now: datetime) -> Dict[str, Any]:
    month = now.strftime("%Y-%m")
    months = (month, prev_month(month))
    errors: Dict[str, str] = {}
    formula = "OR({P&L — Tegishli oy}='%s',{P&L — Tegishli oy}='%s')" % months
    tx_fields = [TX_TURI, TX_MONTH, TX_SERVICE, TX_PNL_REV, TX_PNL_EXP, TX_CAC, TX_PAID_ADS, TX_SELLER, TX_PROJECT, TX_CLIENT_CHANNEL]

    async def safe(name: str, coro: Any) -> Any:
        try:
            return await coro
        except Exception as e:  # noqa: BLE001 — har manba alohida; xato boʻlsa "maʼlumot yoʻq"
            logger.warning("[Panel] %s failed: %s", name, e)
            errors[name] = str(e)[:120]
            return None

    bounds = month_bounds(now)
    txs, prjs, accs, crm_raw = await asyncio.gather(
        safe("airtable", _at_list(TX, tx_fields, formula)),
        safe("projects", _at_list(PRJ, [PRJ_START, PRJ_CLIENT, PRJ_LEFT, PRJ_PAID, PRJ_STAGE])),
        safe("accounts", _at_list(ACC, [ACC_NAME, ACC_BAL, ACC_ACTIVE, ACC_CHECK])),
        safe("amocrm", fetch_crm(amocrm, bounds)),
    )
    fin = finance_by_month(txs or [], months)
    cli = clients_by_month(prjs or [], months)
    crm = crm_by_month(crm_raw[0], crm_raw[1], bounds) if crm_raw else None
    ms = build_metrics(month, fin, cli, crm, receivables(prjs) if prjs is not None else None,
                       cash(accs) if accs is not None else None, sales_rnp.load_targets(month), now, errors)
    return {"month": month, "metrics": ms, "fixes": fix_list(ms, fin, crm, month), "errors": errors}


async def sync_airtable(rows: List[Dict[str, Any]]) -> bool:
    import requests

    from src import config

    key, base = config.AIRTABLE_API_KEY, config.AIRTABLE_BASE_ID
    if not key or not base:
        return False
    ok = True
    for i in range(0, len(rows), 10):
        body = {"performUpsert": {"fieldsToMergeOn": ["Kalit"]}, "typecast": True, "records": rows[i:i + 10]}
        resp = await asyncio.to_thread(requests.patch, f"https://api.airtable.com/v0/{base}/{quote(PANEL_TABLE)}",
                                       headers={"Authorization": f"Bearer {key}"}, json=body, timeout=30)
        if getattr(resp, "status_code", 0) != 200:
            logger.error("[Panel] Airtable upsert %s: %s", getattr(resp, "status_code", "?"), getattr(resp, "text", "")[:300])
            ok = False
    return ok


async def run_panel(amocrm: Any, db: Any, bot: Any, now: datetime, mode: Optional[str] = None, force: bool = False) -> Dict[str, Any]:
    mode = mode or get_mode()
    result: Dict[str, Any] = {"mode": mode, "sent": False, "airtable": False}
    if mode == "off" or (now.hour < PANEL_HOUR and not force):
        return result
    if db is None or not hasattr(db, "claim_job_run"):
        from src.database import Database

        db = Database()
    day, job = now.strftime("%Y-%m-%d"), "owner_panel"
    if not force and not await db.claim_job_run(job, day):
        return result
    data = await collect(amocrm, now)
    result.update(data)
    result["airtable"] = await sync_airtable(airtable_rows(data["metrics"], data["fixes"], data["month"], now))
    text = format_founder(data["metrics"], data["fixes"], data["month"], now)
    result["text"] = text
    from src.services.core.crm.stage_sla import _leader_chat, _send

    chat = _leader_chat()
    if chat and bot is not None:
        await _send(bot, chat, text[:4000])
        result["sent"] = True
    return result
