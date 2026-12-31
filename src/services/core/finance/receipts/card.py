"""Chek kartasining matni va tugmalari."""
from __future__ import annotations

import html
from typing import Any, Dict, List, Optional

from src.services.core.finance.payment_card import ACCOUNTS
from src.services.core.finance.receipts.draft import IN, MOVE, currency_of, missing, money
from src.services.core.finance.receipts.ledger import record_url
from src.services.core.finance.receipts.transfer import title

PREFIX = "chek:"
ICONS = {IN: "🟢", MOVE: "🔁"}
Rows = List[List[Dict[str, str]]]
FIX_HELP = (
    "✏️ Toʻgʻri qiymatni shu xabarga javob qilib yozing, qolganini oʻzim topaman. Masalan:\n\n"
    "<code>500 000</code>\n<code>400$</code>\n<code>22.12.2026</code>\n<code>TBC</code>\n"
    "<code>kategoriya: ijara</code>\n<code>maqsad: Targetologga toʻlov</code>\n"
    "<code>transfer: bankdan korporativ kartaga</code>\n\n"
    "Bir nechtasini alohida qatorlarda yozsa ham boʻladi."
)


def _day(iso: Optional[str]) -> str:
    return ".".join(reversed(iso[:10].split("-"))) if iso else "oʻqilmadi"


def summary(draft: Dict[str, Any], account: Optional[str] = None) -> str:
    currency = currency_of(draft)
    amount = money(draft["amount"], currency) if draft.get("amount") else "oʻqilmadi"
    fee = f" (shundan komissiya {money(draft['commission'], currency)})" if draft.get("commission") else ""
    lines = [
        f"{ICONS.get(draft['kind'], '🔴')} {title(draft['kind'])}: <b>{amount}</b>{fee}",
        f"📅 Sana: {_day(draft.get('date'))}",
        f"📝 Maqsad: {html.escape(draft.get('purpose') or 'oʻqilmadi')}",
    ]
    accounts = [account] if account else draft["accounts"]
    moving = draft["kind"] == MOVE
    lines.append(f"🏦 {'Qayerdan' if moving else 'Hisob'}: {ACCOUNTS[accounts[0]][0] if len(accounts) == 1 else 'tugmadan tanlang'}")
    if moving:
        lines.append(f"🏦 Qayerga: {ACCOUNTS[draft['to']][0] if draft.get('to') else 'aniq emas'}")
        if draft.get("fee"):
            lines.append(f"💸 Komissiya {money(draft['fee'], currency)} bu summaga kirmaydi, alohida chiqim qilib yozing")
    lines.append(f"🗂 Kategoriya: {html.escape(draft['category'][0])}")
    if draft["kind"] == IN and draft.get("duty"):
        lines.append(f"🏛 Davlat boji: {money(draft['duty'])}")
    if draft["kind"] == IN and draft.get("seller"):
        lines.append(f"🙋 Sotuvchi: {html.escape(draft['seller'])}")
    return "\n".join(lines)


def _link(record_id: str, label: str) -> str:
    return f'<a href="{html.escape(record_url(record_id))}">{html.escape(label)}</a>'


def pending(draft: Dict[str, Any], message_id: int, duplicate: Optional[Dict[str, Any]] = None) -> tuple[str, Rows]:
    """Tasdiq kutayotgan karta: matn va tugmalar."""
    fix = {"text": "✏️ Tuzatish", "callback_data": f"{PREFIX}fix:{message_id}"}
    body = "🧾 <b>Chek</b>\n\n" + summary(draft)
    for note in draft.get("notes") or []:
        body += f"\n⚠️ {html.escape(note)}"
    gaps = missing(draft)
    if gaps:
        return f"{body}\n\n⚠️ {', '.join(gaps).capitalize()} aniq emas. Tuzatish tugmasini bosib yozib bering.", [[fix]]
    action, verb = ("new", "Boshqa toʻlov, yozilsin") if duplicate else ("ok", "Tasdiqlash")
    accounts = draft["accounts"]
    rows: Rows = [[{
        "text": f"✅ {verb}" + (f": {ACCOUNTS[key][0]}" if len(accounts) > 1 else ""),
        "callback_data": f"{PREFIX}{action}:{message_id}:{key}",
    }] for key in accounts]
    if duplicate:
        body += "\n\n⚠️ <b>Bu toʻlov Airtableʼda bor boʻlishi mumkin:</b>"
        for found in filter(None, (duplicate, duplicate.get("also"))):
            body += (f"\n{_link(found['id'], found['name'] or 'Yozuv')}, "
                     f"{money(found['amount'], found.get('currency') or 'UZS')}, {_day(found['date'])}")
        rows.append([{"text": "❌ Oʻsha, yozilmasin", "callback_data": f"{PREFIX}no:{message_id}"}])
    else:
        body += "\n\nToʻgʻri boʻlsa, tasdiqlang. Shundan keyin Airtableʼga yozaman."
    rows.append([fix])
    return body, rows


def written(draft: Dict[str, Any], account: str, record_id: str, saved: float, attached: bool, who: str) -> str:
    text = f"🧾 <b>Chek</b>\n\n{summary(draft, account)}\n\n✅ {_link(record_id, 'Airtableʼga yozildi')}. 👤 {html.escape(who)}"
    if draft.get("to") == "korp":
        text += "\n📊 Kunlik hisobotda «Korporativ karta» qoldigʻini ham yozing."
    currency = currency_of(draft)
    if abs(saved - draft["amount"]) >= (0.01 if currency == "USD" else 1):  # Airtable tiyinni saqlamaydi, bu xato emas
        text += f"\n⚠️ Airtable summani {money(saved, currency) if saved else 'boʻsh'} deb saqladi, tekshiring."
    if not draft.get("usd_rate"):
        text += "\n⚠️ Dollar kursi olinmadi, uni Airtableʼda qoʻlda yozing."
    if not attached:
        text += "\n⚠️ Chek fayli yozuvga ulanmadi, uni qoʻlda qoʻshing."
    return text


def already(draft: Dict[str, Any], record_id: str) -> str:
    return f"🧾 <b>Chek</b>\n\n{summary(draft)}\n\n✅ Bu chek {_link(record_id, 'Airtableʼda allaqachon bor')}, qayta yozilmadi."


def rejected(draft: Dict[str, Any], who: str) -> str:
    return f"🧾 <b>Chek</b>\n\n{summary(draft)}\n\n❌ Airtableʼga yozilmadi. 👤 {html.escape(who)}"
