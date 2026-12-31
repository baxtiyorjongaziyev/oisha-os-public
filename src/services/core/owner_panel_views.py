"""Boshqaruv paneli — koʻrsatkichlar yigʻish, Telegram va Airtable formatlash."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from src.services.core.crm.stage_sla import SELLER_NAMES
from src.services.core.crm.staff_address import address_name
from src.services.core.owner_panel_metrics import (
    MISSING,
    OK,
    SRC_AMO,
    SRC_AT,
    _avg,
    _days_in_month,
    _div,
    _pct,
    change,
    metric,
    prev_month,
)


def _finance_metrics(
    month: str, pm: str, c: Dict[str, Any], p: Dict[str, Any], cli: Dict[str, Dict[str, int]],
    recv: Optional[Tuple[float, int]], cash_now: Optional[Tuple[float, List[str]]], errors: Dict[str, str],
) -> List[Dict[str, Any]]:
    ms: List[Dict[str, Any]] = []
    at_err = errors.get("airtable")

    def fin_m(key: str, title: str, cur: float, prev: float, src: str, order: int, reason: str = "") -> None:
        if at_err:
            ms.append(metric("Moliya", key, title, None, None, "soʻm", src, f"Airtable oʻqilmadi: {at_err}", order))
        else:
            ms.append(metric("Moliya", key, title, cur, prev, "soʻm", src, reason, order))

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
    return ms


def _sales_metrics(
    month: str, pm: str, c: Dict[str, Any], p: Dict[str, Any], crm: Optional[Dict[str, Dict[str, Any]]],
    targets: Dict[str, float], now: datetime, errors: Dict[str, str],
) -> List[Dict[str, Any]]:
    ms: List[Dict[str, Any]] = []
    at_err = errors.get("airtable")
    if crm is None:
        reason = f"amoCRM oʻqilmadi: {errors.get('amocrm', '?')}"
        for i, (k, t) in enumerate([("lidlar", "Lidlar soni"), ("lid_uchrashuv", "Lid → uchrashuv"),
                                    ("uchrashuv_tolov", "Uchrashuv → toʻlov"), ("sikl", "Sotuv sikli")], 1):
            ms.append(metric("Sotuv", k, t, None, None, "", SRC_AMO, reason, i))
    else:
        cc, cp = crm[month], crm[pm]
        ms.append(metric("Sotuv", "lidlar", "Lidlar soni (oy ichida yaratilgan)", cc["leads"], cp["leads"], "ta", SRC_AMO, "", 1))
        srcs = sorted(set(cc["sources"]) | set(cp["sources"]),
                      key=lambda s: (-cc["sources"].get(s, 0), -cp["sources"].get(s, 0), s))
        for j, src in enumerate(srcs):
            ms.append(metric("Sotuv", f"manba_{src}", f"Lidlar — {src}", cc["sources"].get(src, 0),
                             cp["sources"].get(src, 0), "ta", f"{SRC_AMO}: Lid manbasi maydoni", "", 10 + j))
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
    if at_err:
        ms.append(metric("Sotuv", "chek", "Oʻrtacha chek", None, None, "soʻm", SRC_AT, f"Airtable oʻqilmadi: {at_err}", 5))
    else:
        ac, ap = _div(c["revenue"], len(c["projects"])), _div(p["revenue"], len(p["projects"]))
        reason = "" if ac is not None else "Bu oy loyihaga bogʻlangan kirim yoʻq"
        if c["no_project_n"]:
            reason = (reason + "; " if reason else "") + f"{c['no_project_n']} ta kirim loyihaga bogʻlanmagan — chek oshib koʻrinishi mumkin"
        ms.append(metric("Sotuv", "chek", "Oʻrtacha chek (kirim / toʻlov kelgan loyiha)", ac, ap, "soʻm",
                         f"{SRC_AT}: Xizmat tushumi ÷ loyihalar", reason, 5))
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
    return ms


def _marketing_metrics(
    month: str, pm: str, c: Dict[str, Any], p: Dict[str, Any],
    cli: Dict[str, Dict[str, int]], crm: Optional[Dict[str, Dict[str, Any]]], errors: Dict[str, str],
) -> List[Dict[str, Any]]:
    ms: List[Dict[str, Any]] = []
    at_err = errors.get("airtable")
    if at_err:
        for i, (k, t) in enumerate([("reklama", "Reklama xarajati"), ("cac", "CAC"), ("sifatli_lid", "Sifatli lid narxi"), ("romi", "ROMI")], 1):
            ms.append(metric("Marketing", k, t, None, None, "", SRC_AT, f"Airtable oʻqilmadi: {at_err}", i))
        return ms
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
    return ms


def _client_metrics(month: str, pm: str, cli: Dict[str, Dict[str, int]], errors: Dict[str, str]) -> List[Dict[str, Any]]:
    ms: List[Dict[str, Any]] = []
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


def build_metrics(month: str, fin: Dict[str, Dict[str, Any]], cli: Dict[str, Dict[str, int]],
                  crm: Optional[Dict[str, Dict[str, Any]]], recv: Optional[Tuple[float, int]],
                  cash_now: Optional[Tuple[float, List[str]]], targets: Dict[str, float],
                  now: datetime, errors: Dict[str, str]) -> List[Dict[str, Any]]:
    pm = prev_month(month)
    c, p = fin[month], fin[pm]
    return [
        *_finance_metrics(month, pm, c, p, cli, recv, cash_now, errors),
        *_sales_metrics(month, pm, c, p, crm, targets, now, errors),
        *_marketing_metrics(month, pm, c, p, cli, crm, errors),
        *_client_metrics(month, pm, cli, errors),
    ]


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
