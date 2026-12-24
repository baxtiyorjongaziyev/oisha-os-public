"""Airtable → amoCRM sinxroni hisoboti (Telegram HTML).

Alohida modul: airtable_payment_sync.py 400 qatordan oshmasligi uchun.
"""
from __future__ import annotations

import html
import logging
from typing import Any, Dict, List, Tuple

logger = logging.getLogger("AirtableAmoSync")

REPORT_LIMIT = 3800  # Telegram 4096 belgidan kam, teg oʻrtasidan kesilmasin


def _som(v: int) -> str:
    return f"{v:,}".replace(",", " ")


def _done_line(tx: Dict[str, Any], act: Dict[str, Any], subdomain: str) -> str:
    parts = ["izoh"]
    if act["price"] is not None:
        parts.append(f"summa {_som(act['price'])}")
    if act["status_id"]:
        parts.append("→ Sotuv boʻldi")
    url = f"https://{subdomain}.amocrm.ru/leads/detail/{int(act['lead_id'])}"
    name = html.escape(str(tx["name"]))
    return f"• {name} ({_som(tx['net'])}) → <a href=\"{url}\">#{int(act['lead_id'])}</a>: {', '.join(parts)}"


def format_report(done: List[Tuple[Dict[str, Any], Dict[str, Any]]], unmatched: List[Dict[str, Any]],
                  mode: str, subdomain: str = "jonbranding") -> str:
    if mode != "live":
        head = "🧪 <b>Airtable → amoCRM (shadow)</b> — amoCRM ga hech narsa yozilmadi, bu faqat reja."
    else:
        head = "🔄 <b>Airtable → amoCRM sinxroni</b>"
    lines = [head]
    if done:
        lines.append(f"\n<b>Bogʻlandi: {len(done)}</b>")
        lines += [_done_line(tx, act, subdomain) for tx, act in done]
    if unmatched:
        lines.append(f"\n<b>Bitimi topilmadi: {len(unmatched)}</b> — Izohga \"amoCRM lid 12345678\" yozing")
        lines += [f"• {html.escape(str(tx['date']))} {html.escape(str(tx['name']))} — {_som(tx['net'])} soʻm"
                  for tx in unmatched]
    if not done and not unmatched:
        lines.append("\nYangi kirim yoʻq.")
    return "\n".join(lines)


def split_report(text: str, limit: int = REPORT_LIMIT) -> List[str]:
    """Hisobotni qator chegarasida boʻlaklarga ajratadi (HTML teg buzilmaydi)."""
    chunks: List[str] = []
    cur = ""
    for line in text.split("\n"):
        line = line if len(line) <= limit else line[:limit]
        if cur and len(cur) + 1 + len(line) > limit:
            chunks.append(cur)
            cur = line
        else:
            cur = f"{cur}\n{line}" if cur else line
    if cur:
        chunks.append(cur)
    return chunks


async def deliver_report(bot: Any, text: str) -> bool:
    from src.services.core.crm.stage_sla import _leader_chat, _send

    chat = _leader_chat()
    if not chat:
        logger.warning("[AT→AMO] hisobot uchun chat sozlanmagan")
        return False
    try:
        for chunk in split_report(text):
            await _send(bot, chat, chunk)
    except Exception as e:  # noqa: BLE001
        logger.error("[AT→AMO] hisobot yuborilmadi: %s", e)
        return False
    return True
