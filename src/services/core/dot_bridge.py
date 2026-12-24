"""ChatGPT Dot ↔ Oisha koʻprigi (Google Sheets orqali).

Dot "Dot takliflari" varagʻiga ``holat=yangi`` qatorlar qoʻshadi. Oisha har 10 daqiqada
ularni oʻqiydi, menejerning leads topicʻiga "Tasdiqlash" / "Rad etish" tugmalari bilan
yuboradi va ``holat`` ni yangilaydi. Mijozga hech narsa avtomatik yuborilmaydi —
tasdiqdan keyin ham xabarni menejer oʻzi yuboradi.

Env: ``DOT_BRIDGE_ENABLED`` (default off), ``DOT_BRIDGE_SHEET_ID``,
``HISOBCHI_GSHEET_CREDS_FILE`` (service account, Hisobchi bilan umumiy).
"""
from __future__ import annotations

import asyncio
import string
import html
import logging
import os
from typing import Any, Dict, List, Optional

from src.private_identity import real_id, real_text
from src.time_utils import get_local_now, is_quiet_hours

logger = logging.getLogger(__name__)

SHEET_TITLE = "Dot takliflari"
HEADERS = [
    "id", "created_at", "mijoz", "amocrm_lead_id", "menejer",
    "kanal", "xabar_matni", "holat", "oisha_izoh",
]
STATUS_NEW = "yangi"
STATUS_SENT = "yuborildi_tasdiqqa"
STATUS_APPROVED = "tasdiqlandi"
STATUS_REJECTED = "rad_etildi"

SALES_GROUP_ID = real_id(-1009000001001)
MANAGER_TOPICS = {real_text("sigmona"): 2976, real_text("omeganzerin"): 120, real_text("tetamura"): 122}

CB_APPROVE = "dotok:"
CB_REJECT = "dotno:"
MAX_DRAFT_CHARS = 3000  # Telegram matn limiti 4096
SHEETS_TIMEOUT_S = 30
_LOCK = asyncio.Lock()  # dispatch va qaror yozuvlari ketma-ket
_GSHEET_SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]


def is_enabled() -> bool:
    return os.getenv("DOT_BRIDGE_ENABLED", "0").strip().lower() in {"1", "true", "yes", "on"}


def topic_for(manager: str) -> Optional[int]:
    return MANAGER_TOPICS.get(str(manager or "").strip().lower())


def _col(name: str) -> int:
    return HEADERS.index(name) + 1


def _status_col() -> int:
    return _col("holat")


def _status_range(row_no: int) -> str:
    """``holat`` + ``oisha_izoh`` (yonma-yon) A1 diapazoni."""
    letters = string.ascii_uppercase
    return f"{letters[_col('holat') - 1]}{row_no}:{letters[_col('oisha_izoh') - 1]}{row_no}"


def _write_status(ws: Any, row_no: int, status: str, note: str = "") -> None:
    ws.update(_status_range(row_no), [[status, note]])


def _creds_path() -> Optional[str]:
    cand = [
        os.getenv("HISOBCHI_GSHEET_CREDS_FILE", ""),
        os.getenv("GSHEET_CREDS_FILE", ""),
        "/home/ubuntu/.secrets/service_account.json",
        "data/service_account.json",
        "service_account.json",
    ]
    return next((p for p in cand if p and os.path.exists(p)), None)


def _open_worksheet() -> Any:
    """Hisobchi bilan bir xil service-account orqali varaqni ochadi (sync)."""
    import gspread
    from google.oauth2.service_account import Credentials

    sheet_id = os.getenv("DOT_BRIDGE_SHEET_ID", "").strip()
    if not sheet_id:
        raise RuntimeError("DOT_BRIDGE_SHEET_ID yoʻq")
    creds_file = _creds_path()
    if not creds_file:
        raise RuntimeError("service account fayli topilmadi")
    creds = Credentials.from_service_account_file(creds_file, scopes=_GSHEET_SCOPES)
    client = gspread.authorize(creds)
    client.set_timeout(SHEETS_TIMEOUT_S)
    book = client.open_by_key(sheet_id)
    try:
        ws = book.worksheet(SHEET_TITLE)
    except gspread.WorksheetNotFound:
        ws = book.add_worksheet(title=SHEET_TITLE, rows=1000, cols=len(HEADERS))
        ws.append_row(HEADERS)
        return ws
    check_headers(ws.row_values(1))
    return ws


def check_headers(row: List[Any]) -> None:
    got = [str(v).strip() for v in row[: len(HEADERS)]]
    if got != HEADERS:
        raise RuntimeError(f"'{SHEET_TITLE}' sarlavhalari mos emas: {got}")


def pending_rows(records: List[Dict[str, Any]]) -> List[tuple[int, Dict[str, Any]]]:
    """``holat=yangi`` qatorlar: (sheet qator raqami, yozuv). Sarlavha = 1-qator."""
    out = []
    for idx, rec in enumerate(records, start=2):
        if str(rec.get("holat") or "").strip().lower() == STATUS_NEW and str(rec.get("id") or "").strip():
            out.append((idx, rec))
    return out


def build_card(rec: Dict[str, Any]) -> str:
    lead = str(rec.get("amocrm_lead_id") or "").strip()
    lead_line = f"• <b>amoCRM:</b> <code>#{html.escape(lead)}</code>\n" if lead else ""
    draft = str(rec.get("xabar_matni") or "")
    if len(draft) > MAX_DRAFT_CHARS:
        draft = draft[:MAX_DRAFT_CHARS] + "… (toʻliq matn jadvalda)"
    return (
        "🤖 <b>Dot taklifi</b> — tasdiqlang\n\n"
        f"• <b>ID:</b> <code>{html.escape(str(rec.get('id') or ''))}</code>\n"
        f"• <b>Mijoz:</b> {html.escape(str(rec.get('mijoz') or '-'))}\n"
        f"{lead_line}"
        f"• <b>Kanal:</b> {html.escape(str(rec.get('kanal') or '-'))}\n\n"
        f"<blockquote>{html.escape(draft)}</blockquote>\n\n"
        "ℹ️ Tasdiqlangandan keyin ham mijozga xabarni <b>oʻzingiz</b> yuborasiz."
    )


def build_keyboard(row_id: str) -> Dict[str, Any]:
    return {"inline_keyboard": [[
        {"text": "✅ Tasdiqlash", "callback_data": f"{CB_APPROVE}{row_id}"[:64]},
        {"text": "❌ Rad etish", "callback_data": f"{CB_REJECT}{row_id}"[:64]},
    ]]}


def _default_bot() -> Any:
    from src import config
    from src.services.core.telegram.ai_features.bot_api_client import TelegramBotAPI10Client

    token = config.BOT_TOKEN
    token = token.get_secret_value() if hasattr(token, "get_secret_value") else str(token or "")
    return TelegramBotAPI10Client(token) if token else None


async def _sheet(fn: Any, *args: Any) -> Any:
    return await asyncio.wait_for(asyncio.to_thread(fn, *args), SHEETS_TIMEOUT_S + 5)


async def poll_and_dispatch(*, ws: Any = None, bot: Any = None, now: Any = None) -> int:
    """Yangi takliflarni menejerlarga yuboradi. Qaytaradi: yuborilganlar soni.

    Qator yuborishdan OLDIN ``yuborildi_tasdiqqa`` deb band qilinadi: takroriy
    poll yoki parallel callback dublikat/qaror ustidan yozishga olib kelmaydi.
    Yuborish xato boʻlsa qator ``yangi`` ga qaytariladi.
    """
    if not is_enabled():
        return 0
    if is_quiet_hours(now or get_local_now()):
        return 0
    if _LOCK.locked():
        return 0
    async with _LOCK:
        ws = ws or await _sheet(_open_worksheet)
        bot = bot or _default_bot()
        if bot is None:
            logger.warning("[DOT-BRIDGE] BOT_TOKEN yoʻq")
            return 0
        records = await _sheet(ws.get_all_records)
        sent = 0
        for row_no, rec in pending_rows(records):
            topic = topic_for(rec.get("menejer"))
            if topic is None:
                await _sheet(_write_status, ws, row_no, STATUS_NEW,
                             f"nomaʼlum menejer: {rec.get('menejer')}")
                continue
            await _sheet(_write_status, ws, row_no, STATUS_SENT, "")
            try:
                await bot.call("sendMessage", {
                    "chat_id": SALES_GROUP_ID,
                    "message_thread_id": topic,
                    "text": build_card(rec),
                    "parse_mode": "HTML",
                    "reply_markup": build_keyboard(str(rec["id"]).strip()),
                })
            except Exception as exc:
                logger.warning("[DOT-BRIDGE] id=%s yuborilmadi: %s", rec.get("id"), type(exc).__name__)
                await _sheet(_write_status, ws, row_no, STATUS_NEW, f"yuborilmadi: {type(exc).__name__}")
                continue
            sent += 1
    if sent:
        logger.info("[DOT-BRIDGE] %s ta taklif tasdiqqa yuborildi", sent)
    return sent


def find_row(ws: Any, row_id: str) -> Optional[int]:
    ids = ws.col_values(_col("id"))
    for idx, value in enumerate(ids[1:], start=2):
        if str(value).strip() == row_id:
            return idx
    return None


def is_authorized(sender_id: int, manager: str) -> bool:
    """Faqat taklif biriktirilgan menejer yoki Owner qaror qila oladi."""
    owner = os.getenv("OWNER_ID", "").strip()
    if owner.lstrip("-").isdigit() and int(owner) == int(sender_id or 0):
        return True
    from src.services.core.crm.team_roster import find_staff

    staff = find_staff(str(manager or "").strip().lower())
    return bool(staff and getattr(staff, "tg_user_id", None) and int(staff.tg_user_id) == int(sender_id or 0))


async def apply_decision(row_id: str, approved: bool, who: str, sender_id: int, *, ws: Any = None) -> str:
    """Qaytaradi: ``ok`` | ``not_found`` | ``forbidden`` | ``already``."""
    async with _LOCK:
        ws = ws or await _sheet(_open_worksheet)
        row_no = await _sheet(find_row, ws, row_id)
        if row_no is None:
            return "not_found"
        row = await _sheet(ws.row_values, row_no)
        rec = dict(zip(HEADERS, list(row) + [""] * len(HEADERS)))
        if not is_authorized(sender_id, rec.get("menejer", "")):
            return "forbidden"
        if str(rec.get("holat") or "").strip().lower() != STATUS_SENT:
            return "already"
        status = STATUS_APPROVED if approved else STATUS_REJECTED
        await _sheet(_write_status, ws, row_no, status, f"{status}: {who} {get_local_now():%Y-%m-%d %H:%M}")
        saved = await _sheet(ws.row_values, row_no)
        ok = len(saved) >= _status_col() and str(saved[_status_col() - 1]).strip() == status
        return "ok" if ok else "not_found"


_ANSWERS = {
    "not_found": "Taklif jadvalda topilmadi.",
    "forbidden": "⛔ Bu taklif boshqa menejerga biriktirilgan.",
    "already": "Bu taklif boʻyicha qaror allaqachon qabul qilingan.",
}


async def decide(data: str, sender_id: int, who: str) -> tuple[str, str]:
    """Runtime-mustaqil qaror: (natija kodi, foydalanuvchiga javob)."""
    approved = data.startswith(CB_APPROVE)
    row_id = data.split(":", 1)[1]
    try:
        result = await apply_decision(row_id, approved, who, sender_id)
    except Exception as exc:
        logger.error("[DOT-BRIDGE] callback xatosi id=%s: %s", row_id, type(exc).__name__)
        return "error", "⚠️ Jadvalga yozilmadi, qayta urining."
    if result != "ok":
        return result, _ANSWERS[result]
    return "ok", "✅ Tasdiqlandi" if approved else "❌ Rad etildi"


async def handle_callback(data: str, event: Any) -> None:
    """Telethon CallbackQuery: ``dotok:<id>`` / ``dotno:<id>``."""
    from telethon import Button

    sender = await event.get_sender()
    who = getattr(sender, "first_name", None) or str(getattr(event, "sender_id", ""))
    result, label = await decide(data, int(getattr(event, "sender_id", 0) or 0), who)
    await event.answer(label)
    if result != "ok":
        return
    try:
        msg = await event.get_message()
        await event.edit(f"{msg.message}\n\n{label} — {who}", parse_mode=None, buttons=Button.clear())
    except Exception as exc:
        logger.debug("[DOT-BRIDGE] edit xatosi: %s", exc)


async def handle_aiogram_callback(callback: Any) -> None:
    """Aiogram CallbackQuery adapteri."""
    user = getattr(callback, "from_user", None)
    who = getattr(user, "first_name", None) or str(getattr(user, "id", ""))
    result, label = await decide(str(callback.data or ""), int(getattr(user, "id", 0) or 0), who)
    await callback.answer(label)
    if result != "ok" or getattr(callback, "message", None) is None:
        return
    try:
        msg = callback.message
        await msg.edit_text(f"{msg.text or ''}\n\n{label} — {who}", reply_markup=None)
    except Exception as exc:
        logger.debug("[DOT-BRIDGE] aiogram edit xatosi: %s", exc)
