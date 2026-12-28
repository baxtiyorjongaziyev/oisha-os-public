"""Telegram Business javob yordamchilari: ruxsat, xavfsizlik tekshiruvlari va yetkazish."""
from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Set

from src.services.core.business_reply import applicants
from src.services.core.business_reply import context as ctx_mod
from src.services.core.business_reply import drafts, handoff, lessons, llm, promises, style_memory

logger = logging.getLogger("src.services.core.business_reply.handler")

VALID_MODES = ("off", "draft", "live")
FOLLOW_UP_DUE_SECONDS = 3600
_PRIVATE_MARKERS = ("shaxsiy", "oilaviy", "oila", "личн", "семей", "семья", "личка", "шахсий", "оила")


def business_mode() -> str:
    mode = os.getenv("MRJON_BUSINESS_MODE", "draft").strip().lower()
    return mode if mode in VALID_MODES else "draft"


def _live_providers() -> Set[str]:
    """Javobi mijozga toʻgʻridan-toʻgʻri ketishi mumkin boʻlgan modellar (`MRJON_LIVE_PROVIDERS`)."""
    raw = os.getenv("MRJON_LIVE_PROVIDERS", "anthropic,gemini")
    return {p.strip().lower() for p in raw.split(",") if p.strip()}


def _bot_token() -> str:
    from src.settings import settings

    token = settings.BOT_TOKEN.get_secret_value() if settings.BOT_TOKEN else ""
    return os.environ.get("BOT_TOKEN") or token


def _connection(connection_id: str) -> Dict[str, Any]:
    from src.api.routes.state import api_state

    return api_state.business_connections.get(connection_id) or {}


def _int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _owner_id(connection: Dict[str, Any]) -> int:
    from src.settings import settings

    configured = _int(getattr(settings, "OWNER_ID", 0))
    connected = _int((connection.get("user") or {}).get("id")) or _int(connection.get("user_id"))
    return connected or configured


def _authorized(connection: Dict[str, Any]) -> bool:
    """Faqat OWNER_ID ulagan akkaunt CRM kontekstini oladi (begona ulanish rad etiladi)."""
    from src.settings import settings

    configured = _int(getattr(settings, "OWNER_ID", 0))
    connected = _int((connection.get("user") or {}).get("id")) or _int(connection.get("user_id"))
    return bool(configured) and connected == configured


async def _resolve_connection(connection_id: str, client: Any = None) -> Dict[str, Any]:
    """Keshda boʻlmasa (restartdan keyin) ulanishni Bot API dan soʻrab olish."""
    from src.api.routes.state import api_state

    cached = _connection(connection_id)
    if cached or not connection_id:
        return cached
    try:
        if client is None:
            from src.services.core.telegram.telegram_ai_features import TelegramBotAPI10Client

            client = TelegramBotAPI10Client(_bot_token())
        fetched = await asyncio.wait_for(
            client.call("getBusinessConnection", {"business_connection_id": connection_id}), 10
        )
    except Exception as exc:
        logger.warning("[BIZ] getBusinessConnection xato: %s", str(exc)[:200])
        return {}
    if isinstance(fetched, dict) and fetched.get("is_enabled", True):
        api_state.business_connections[connection_id] = fetched
        return fetched
    return {}


def _can_reply(connection: Dict[str, Any]) -> bool:
    rights = connection.get("rights") or {}
    return bool(rights.get("can_reply", connection.get("can_reply", False)))


def learn_from_owner(chat_id: int, reply: str, ts: Any = None) -> None:
    rows = ctx_mod._memory_rows(chat_id)
    client_lines = []
    for _, who, text in reversed(rows):
        if who != "Mijoz":
            break
        client_lines.insert(0, text)
    if not client_lines:
        return
    try:
        style_memory.spawn(style_memory.learn(chat_id, " ".join(client_lines), reply, ts))
        style_memory.spawn(lessons.on_owner_reply(chat_id, reply))
    except RuntimeError:
        pass


async def _kill_switch_pulled() -> bool:
    """Oishaning umumiy avto-javob kill switch (/pause_auto) Business live ni ham toʻxtatadi."""
    from src.services.api_server.helpers import _get_db_instance, _maybe_await
    from src.services.core.auto_reply_gate import FLAG_KILL_SWITCH

    try:
        db = await asyncio.wait_for(_maybe_await(_get_db_instance()), 5)
        if db is None:
            return True
        stored = await asyncio.wait_for(db.get_state(FLAG_KILL_SWITCH), 5)
        return stored is not None and str(stored).lower() in ("0", "false", "off", "no")
    except Exception:
        return True


async def _fetch_dialog_filters(client: Any) -> Any:
    from telethon import functions

    return await asyncio.wait_for(client(functions.messages.GetDialogFiltersRequest()), 6)


async def _personal_contact_reason(chat_id: int) -> str:
    """Shaxsiy papkani tekshirish (fail-closed: tekshirib boʻlmasa ham qoralama)."""
    try:
        from src.context import app_ctx
        from src.entrypoint.filters import (
            _EXCLUDED_FOLDER_USER_CACHE,
            _dialog_filter_title,
            _excluded_folder_keywords,
            _folder_exclusion_enabled,
            _peer_user_id,
        )

        if not _folder_exclusion_enabled():
            return ""
        if _EXCLUDED_FOLDER_USER_CACHE.get("expires_at", 0.0) > time.time():
            return "shaxsiy papkadagi kontakt" if int(chat_id) in (_EXCLUDED_FOLDER_USER_CACHE.get("user_ids") or set()) else ""
        client = getattr(app_ctx, "client", None)
        if not callable(client):
            return "shaxsiy papka tekshirilmadi"
        raw_filters = await _fetch_dialog_filters(client)
        flt_list = getattr(raw_filters, "filters", raw_filters)
        keywords = _excluded_folder_keywords()
        for df in flt_list or []:
            title = _dialog_filter_title(df).lower()
            if not title or not any(kw in title for kw in keywords):
                continue
            for attr in ("include_peers", "pinned_peers"):
                for peer in getattr(df, attr, []) or []:
                    uid = _peer_user_id(peer)
                    if uid and int(uid) == int(chat_id):
                        return "shaxsiy papkadagi kontakt"
        return ""
    except Exception:
        return "shaxsiy papka tekshirilmadi"


async def forced_draft_reason(
    chat_id: int, text: str, draft: llm.Draft, connection: Dict[str, Any], history: Any = (), *,
    personal_reason_fn: Callable[..., Any] = _personal_contact_reason,
    live_providers_fn: Callable[[], Set[str]] = _live_providers,
    can_reply_fn: Callable[[Dict[str, Any]], bool] = _can_reply,
) -> str:
    from src.services.core.auto_reply_gate import ESCALATION_TRIGGERS

    low = (text or "").lower()
    trigger = next((t for t in ESCALATION_TRIGGERS if t in low), "")
    if trigger:
        return f"shikoyat belgisi: {trigger}"
    if draft.owner_reason:
        return draft.owner_reason
    if llm.denies_ai(draft.text):
        return "javob oʻzini odam deb koʻrsatdi (rostgoʻylik qoidasi)"
    if not draft.text or llm.leaks_marker(draft.text):
        return "javob matni boʻsh yoki ichida ichki belgi qolgan"
    promise = promises.overpromise(draft.text, text, history)
    if promise:
        return promise
    if draft.provider.lower() not in live_providers_fn():
        return f"zaxira model ({draft.provider}) javobi tekshiruvsiz yuborilmaydi"
    personal = await personal_reason_fn(chat_id)
    if personal:
        return personal
    if not can_reply_fn(connection):
        return "botda javob yozish ruxsati yoʻq"
    return ""


async def _send(client: Any, payload: Dict[str, Any]) -> bool:
    try:
        await asyncio.wait_for(client.call("sendMessage", payload), 15)
        return True
    except Exception as exc:
        logger.warning("[BIZ] Telegram sendMessage xato: %s", str(exc)[:200])
        return False


async def notify_owner(
    client: Any, owner_id: int, text: str, draft_id: str = "", *, send_fn: Callable[..., Any] = _send
) -> bool:
    if not owner_id:
        return False
    payload: Dict[str, Any] = {"chat_id": owner_id, "text": text[:4000]}
    if draft_id:
        payload["reply_markup"] = {
            "inline_keyboard": [[
                {"text": "✅ Yuborish", "callback_data": f"bizdraft:send:{draft_id}"},
                {"text": "❌ Bekor", "callback_data": f"bizdraft:drop:{draft_id}"},
            ]]
        }
    return await send_fn(client, payload)


async def _open_amocrm_task(lead_ids: Any, text: str) -> str:
    """Birinchi ochiq bitimga 1 soatlik vazifa. Natija egaga koʻrsatiladigan qisqa holat."""
    from src.services.api_server.helpers import _get_amocrm_instance

    if not lead_ids:
        return "amoCRMda bitim topilmadi, vazifa ochilmadi"
    amo = _get_amocrm_instance()
    if amo is None:
        return "amoCRM ulanmagan, vazifa ochilmadi"
    try:
        ok = await asyncio.wait_for(
            amo.create_task(int(lead_ids[0]), text[:500], int(time.time()) + FOLLOW_UP_DUE_SECONDS), 15
        )
    except Exception as exc:
        logger.warning("[BIZ] amoCRM vazifa xato: %s", str(exc)[:200])
        ok = False
    return f"amoCRMda vazifa ochildi (bitim #{lead_ids[0]})" if ok else "amoCRM vazifasini ochib boʻlmadi"


def _is_private_matter(reason: str) -> bool:
    """Shaxsiy/oilaviy masala sotuv guruhiga chiqmaydi, faqat egasida qoladi."""
    low = (reason or "").lower()
    return any(re.search(r"\b" + marker, low) for marker in _PRIVATE_MARKERS)


async def queue_handoff(
    message: Dict[str, Any], ctx: Any, text: str, reason: str, *,
    personal_reason_fn: Callable[..., Any] = _personal_contact_reason,
) -> Dict[str, Any]:
    """Mijozni sotuv guruhi navbatiga qoʻyish. Mijozga hech narsa yozilmaydi."""
    if not handoff.enabled():
        return {}
    personal = await personal_reason_fn(int(ctx.chat_id))
    if personal or _is_private_matter(reason):
        await handoff.resolve(int(ctx.chat_id))
        return {"status": "skipped", "reason": personal or "shaxsiy masala"}
    try:
        res = await handoff.schedule(
            int(ctx.chat_id), client_name=str(ctx.name or ""), username=str(ctx.username or ""),
            now=datetime.fromtimestamp(int(message["date"]), timezone.utc).astimezone(
                handoff._local_now().tzinfo) if message.get("date") else None,
            client_text=text, reason=reason, lead_ids=list(getattr(ctx, "lead_ids", []) or []),
        )
    except Exception:
        logger.exception("[BIZ] sotuv navbatiga qoʻyib boʻlmadi")
        return {}
    return res


async def leave_applicant(chat_id: int) -> Dict[str, Any]:
    """Nomzodga javob yozilmaydi; sotuv navbatiga tushib qolgan boʻlsa, olib tashlanadi."""
    if handoff.enabled():
        try:
            await handoff.resolve(chat_id, "Ish soʻragan nomzod, egasi oʻzi javob beradi. Karta yopildi.")
        except Exception:
            logger.exception("[BIZ] nomzod sotuv navbatidan olinmadi")
    return {"status": "skipped", "reason": applicants.REASON}


async def execute_draft_action_impl(
    action: str, draft_id: str, actor_id: int, *, client: Any = None,
    kill_switch_fn: Callable[[], Any] = _kill_switch_pulled,
    send_live_fn: Callable[..., Any],
    bot_token_fn: Callable[[], str] = _bot_token,
) -> Dict[str, Any]:
    """Egasi qoralama tugmasini bosganda yuborish yoki bekor qilish."""
    from src.services.core.telegram.telegram_ai_features import TelegramBotAPI10Client

    entry, err = await drafts.claim_pending_draft(draft_id, actor_id)
    if not entry:
        return {"ok": False, "message": err}
    if action == "drop":
        return {"ok": True, "status": "dropped", "message": "Qoralama bekor qilindi."}
    if action != "send":
        await drafts.restore_pending_draft(draft_id, entry)
        return {"ok": False, "message": "Nomaʼlum amal."}

    if await kill_switch_fn():
        await drafts.restore_pending_draft(draft_id, entry)
        return {"ok": False, "status": "blocked", "message": "Avto-javob toʻxtatilgan (/pause_auto)."}
    if not await ctx_mod.still_latest(
        entry["chat_id"], owner_id=entry["owner_id"], message_id=entry["message_id"], expected_text=entry["expected_text"]
    ):
        return {"ok": False, "status": "stale", "message": "Suhbatda yangi xabar bor — qoralama eskirgan."}

    bot_client = client or TelegramBotAPI10Client(bot_token_fn())
    sent = await send_live_fn(
        bot_client, {"message_id": entry.get("message_id")}, entry["connection_id"], entry["chat_id"], entry["text"]
    )
    if sent:
        try:
            await handoff.on_outgoing_message(int(entry["chat_id"]), by_oisha=True)
        except Exception:
            logger.debug("[BIZ] sotuv navbati yopilmadi", exc_info=True)
        return {"ok": True, "status": "sent", "message": "Javob mijozga yuborildi ✅"}
    await drafts.restore_pending_draft(draft_id, entry)
    return {"ok": False, "status": "failed", "message": "Yuborishda xatolik yuz berdi."}


async def _style_examples(text: str):
    try:
        return await asyncio.wait_for(style_memory.examples(text), 10)
    except Exception:
        logger.debug("[BIZ] uslub namunalari olinmadi", exc_info=True)
        return []
