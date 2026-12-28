"""Airtable Tranzaksiyalar guruh-yordamchi nazorat dayjesti (faqat oʻqish)."""

from __future__ import annotations

import html
import logging
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from src.schedulers.moliya.helpers import read_table_checked, select_name

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Guruh-yordamchi rejimi: Oisha hech narsa yozmaydi, faqat guruhda eslatadi.
# ---------------------------------------------------------------------------

DEFAULT_BASE_ID = "app8xoyx1XCumYFXV"
TX_TABLE_ID = "tblrqxqIzyrvg7XpQ"
ERROR_LOOKBACK_DAYS = 3
ALERT_JOB_PREFIX = "at_group_alert:"
TRANSFER_HINTS = (
    "kartaga tushir",
    "konvert",
    "naqdga",
    "naqd pulga",
    "yechib ol",
    "hisobga oʻtkaz",
)


@dataclass(frozen=True)
class DigestItem:
    record_id: str
    title: str
    sana: str
    detail: str
    kind: str  # "gap" | "error"


def record_link(record_id: str) -> str:
    from src.settings import settings

    base = str(getattr(settings, "AIRTABLE_BASE_ID", None) or DEFAULT_BASE_ID)
    return f"https://airtable.com/{base}/{TX_TABLE_ID}/{record_id}"


def collect_gaps(tx_records: list[dict]) -> list[DigestItem]:
    """Tranzaksiyalardagi toʻldirilishi kerak kataklar (Hisoblar/Fakt saldo kirmaydi)."""
    out: list[DigestItem] = []
    for r in tx_records:
        f = r.get("fields") or {}
        if select_name(f.get("Holat")) == "Bekor qilingan":
            continue
        rid = str(r.get("id") or "")
        if not rid:
            continue
        title = str(f.get("Tranzaksiya") or "Nomsiz tranzaksiya")
        sana = str(f.get("Sana") or "")[:10]
        if not f.get("Hisobot oyi"):
            out.append(DigestItem(rid, title, sana, "Hisobot oyi", "gap"))
        if not f.get("Loyiha") and select_name(f.get("Turi")) == "Kirim":
            out.append(DigestItem(rid, title, sana, "Loyiha", "gap"))
    return out


def _has_any(f: dict, prefix: str) -> bool:
    return any(k.startswith(prefix) and f.get(k) not in (None, "", [], 0) for k in f)


def fail_reasons(f: dict) -> list[str]:
    """Nazorat holati formulasidagi FAIL qoidalaridan sababni chiqaradi."""
    reasons: list[str] = []
    turi = select_name(f.get("Turi"))
    missing = [k for k in ("Sana", "Turi", "Summa", "Hisob") if not f.get(k)]
    if missing:
        reasons.append("majburiy maydon boʻsh: " + ", ".join(missing))
    if select_name(f.get("Valyuta")) == "USD" and not _has_any(f, "Kurs"):
        reasons.append("USD tranzaksiya kurssiz (Kurs boʻsh)")
    if turi == "Transfer" and not (_has_any(f, "Qabul hisob") and _has_any(f, "Qabul summa")):
        reasons.append("Transfer: qabul hisobi yoki qabul summasi boʻsh")
    if turi == "Chiqim":
        text = " ".join(str(f.get(k) or "") for k in ("Tranzaksiya", "Izoh", "Tavsif")).lower()
        if any(h in text for h in TRANSFER_HINTS):
            reasons.append(
                "hisoblar orasidagi koʻchishga oʻxshaydi — Turi «Transfer» boʻlishi kerak, «Chiqim» emas"
            )
    pnl = str(f.get("P&L — Hisob nazorati") or "")
    if pnl.startswith("XATO:") and not reasons:
        reasons.append(f"P&L — Hisob nazorati: {pnl}")
    if not reasons:
        reasons.append("Nazorat holati = FAIL")
    return reasons


def collect_errors(tx_records: list[dict], today_iso: str) -> list[DigestItem]:
    """Oxirgi 3 kundagi FAIL yoki "XATO:" yozuvlar."""
    cutoff = (date.fromisoformat(today_iso) - timedelta(days=ERROR_LOOKBACK_DAYS)).isoformat()
    out: list[DigestItem] = []
    for r in tx_records:
        f = r.get("fields") or {}
        rid = str(r.get("id") or "")
        sana = str(f.get("Sana") or "")[:10]
        if not rid or not sana or sana < cutoff:
            continue
        holat = str(f.get("Nazorat holati") or "")
        pnl = str(f.get("P&L — Hisob nazorati") or "")
        if holat != "FAIL" and not pnl.startswith("XATO:"):
            continue
        title = str(f.get("Tranzaksiya") or "Nomsiz tranzaksiya")
        out.append(DigestItem(rid, title, sana, "; ".join(fail_reasons(f)), "error"))
    return out


def format_digest(gaps: list[DigestItem], errors: list[DigestItem]) -> str:
    def _line(it: DigestItem) -> str:
        return (
            f"• <a href=\"{record_link(it.record_id)}\">{html.escape(it.title)}</a> "
            f"({it.sana or 'sanasiz'}) — {html.escape(it.detail)}"
        )

    parts = ["🧾 <b>Airtable nazorati</b> (Tranzaksiyalar)"]
    if errors:
        parts.append("\n❗ <b>Tuzatish kerak</b> (ustun: <i>Nazorat holati</i> = FAIL):")
        parts.extend(_line(e) for e in errors)
    if gaps:
        parts.append("\n✏️ <b>Toʻldirilishi kerak:</b>")
        parts.extend(_line(g) for g in gaps)
    return "\n".join(parts)


def alert_key(it: DigestItem) -> str:
    return f"{ALERT_JOB_PREFIX}{it.kind}:{it.record_id}:{it.detail}"[:250]


async def run_daily_group_digest(
    now: Any = None,
    *,
    read_records: Any = None,
    send_group: Any = None,
    claim: Any = None,
    release: Any = None,
) -> bool:
    """Kuniga bir marta moliya guruhining balans topigiga jamlangan eslatma.

    Har bir ogohlantirish (yozuv + sabab) DB claim bilan faqat bir marta
    yuboriladi. Airtableʼga hech narsa yozilmaydi. Quiet-hours da jim.
    """
    from src.time_utils import get_local_now, is_quiet_hours

    now = now or get_local_now()
    if is_quiet_hours(now):
        return False
    if read_records is None:
        async def read_records() -> tuple[list[dict], bool]:
            return await read_table_checked("Tranzaksiyalar")
    if send_group is None:
        from src.schedulers.moliya.helpers import send

        async def send_group(text: str) -> bool:
            return await send(text, "HISOBCHI_BALANCE_TOPIC_ID")
    if claim is None or release is None:
        from src.db import get_db

        db = get_db()
        claim = claim or db.claim_job_run
        release = release or db.release_job_run

    records, ok = await read_records()
    if not ok:
        return False
    today_iso = now.strftime("%Y-%m-%d")
    fresh: list[DigestItem] = []
    for it in collect_errors(records, today_iso) + collect_gaps(records):
        try:
            if await claim(alert_key(it), "once"):
                fresh.append(it)
        except Exception:
            logger.warning("[AIRTABLE-GAP] claim ishlamadi", exc_info=True)
    if not fresh:
        return True
    errors = [i for i in fresh if i.kind == "error"]
    gaps = [i for i in fresh if i.kind == "gap"]
    if await send_group(format_digest(gaps, errors)):
        return True
    for it in fresh:
        try:
            await release(alert_key(it), "once")
        except Exception:
            logger.warning("[AIRTABLE-GAP] release ishlamadi", exc_info=True)
    return False
