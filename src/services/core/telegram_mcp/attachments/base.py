"""Umumiy qismlar: vosita tavsifi, xato turi, ulanish va chatni topish."""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

_SELF = {"me", "self", "saved", "saved messages"}
TASHKENT = timezone(timedelta(hours=5))


class MediaError(ValueError):
    """Egaga va agentga koʻrsatiladigan tushunarli xato."""


@dataclass(frozen=True)
class ToolSpec:
    name: str
    title: str
    handler: Callable[..., Any]
    read: bool = False
    destructive: bool = False


async def connect() -> Any:
    from telegram_mcp.runtime import ensure_connected, get_client

    client = get_client()
    await ensure_connected(client)
    return client


async def find_chat(client: Any, chat_id: int | str) -> Any:
    from telegram_mcp.runtime import resolve_entity

    if isinstance(chat_id, str):
        text = chat_id.strip()
        if text.lower() in _SELF:
            return await client.get_input_entity("me")
        chat_id = int(text) if text.lstrip("-").isdigit() else text
    return await resolve_entity(chat_id, client)


def clean(value: Any, limit: int = 4096) -> str:
    """Telegramdan kelgan matn: boshqaruv belgilarisiz (ishonchsiz maʼlumot)."""
    from telegram_mcp.runtime import sanitize_user_content

    return sanitize_user_content(str(value), limit) if value else ""


def when(value: str | None) -> datetime | None:
    """Rejalashtirish vaqti. Mintaqasi yozilmagan vaqt Toshkent vaqti hisoblanadi."""
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError as exc:
        raise MediaError("Vaqt 2026-12-31T18:00 koʻrinishida yoziladi.") from exc
    moment = moment if moment.tzinfo else moment.replace(tzinfo=TASHKENT)
    if moment <= datetime.now(timezone.utc):
        raise MediaError("Rejalashtirilgan vaqt oʻtib ketgan.")
    return moment


def sent(message: Any, kind: str, **extra: Any) -> str:
    """Natija: xabar matnisiz, faqat raqami va turi (tasdiq jurnaliga ham shu yoziladi)."""
    items = message if isinstance(message, list) else [message]
    ids = [getattr(item, "id", None) for item in items]
    if not ids or any(i is None for i in ids):
        raise MediaError("Telegram xabar raqamini qaytarmadi, yuborilgani tasdiqlanmadi.")
    body: dict[str, Any] = {"ok": True, "kind": kind}
    body["message_ids" if isinstance(message, list) else "message_id"] = ids if isinstance(message, list) else ids[0]
    return json.dumps({**body, **extra}, ensure_ascii=False)
