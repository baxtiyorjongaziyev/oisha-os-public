"""Mijoz bilan umumiy Telegram guruhlar va u yerdagi oxirgi yozishmalarni yigʻish."""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, List, Set, Tuple

logger = logging.getLogger(__name__)

GROUP_LIMIT = 5


def _fmt_time(value: Any) -> str:
    if isinstance(value, (int, float)) and value > 0:
        from datetime import timezone

        value = datetime.fromtimestamp(value, timezone.utc)
    if isinstance(value, datetime):
        from src.time_utils import get_local_now

        return value.astimezone(get_local_now().tzinfo).strftime("%d.%m %H:%M")
    return ""


def media_tag(msg: Any) -> str:
    """Xabardagi media/fayl turini qisqa matn tegiga aylantirish."""
    if getattr(msg, "voice", None) or getattr(msg, "audio", None):
        return "[ovozli xabar]"
    if getattr(msg, "video_note", None) or getattr(msg, "video", None):
        return "[video]"
    if getattr(msg, "photo", None):
        return "[rasm]"
    doc = getattr(msg, "document", None) or getattr(msg, "media", None)
    fname = getattr(getattr(msg, "file", None), "name", None)
    if fname:
        return f"[fayl: {fname[:60]}]"
    return "[media]" if doc else ""


def _internal_group_ids() -> Set[int]:
    """Agentlik ichki guruhlari ID larini ham xom, ham -100... shaklda yigʻish."""
    from src.settings import settings

    ids: Set[int] = set()
    for raw in (
        getattr(settings, "TEAM_GROUP_ID", 0),
        getattr(settings, "CRM_GROUP_ID", 0),
        getattr(settings, "HISOBCHI_FINANCE_GROUP_ID", 0),
        getattr(settings, "TASKS_GROUP_ID", 0),
    ):
        if not raw:
            continue
        pos = abs(int(raw))
        ids.add(pos)
        if pos > 1_000_000_000_000:
            ids.add(pos - 1_000_000_000_000)
    return ids


def is_internal_group(chat: Any, internal_ids: Set[int]) -> bool:
    cid = abs(int(getattr(chat, "id", 0) or 0))
    return bool(cid) and (cid in internal_ids or (cid + 1_000_000_000_000) in internal_ids)


def rank_group(chat: Any, client_name: str, internal_ids: Set[int]) -> Tuple[int, int]:
    """Mijozga tegishli loyiha guruhlarini birinchi oʻringa chiqarish."""
    if is_internal_group(chat, internal_ids):
        return (3, 999999)
    title = str(getattr(chat, "title", "") or "").lower()
    first = client_name.split()[0].lower() if client_name.strip() else ""
    name_hit = bool(first and len(first) >= 3 and first in title)
    members = int(getattr(chat, "participants_count", 0) or 0)
    is_mega = bool(getattr(chat, "megagroup", False) or getattr(chat, "broadcast", False))
    if name_hit:
        return (0, members)
    if not is_mega or (0 < members <= 40):
        return (1, members)
    return (2, members or 5000)


def group_speaker(msg: Any, client_id: int) -> str:
    if getattr(msg, "out", False):
        return "Men"
    sid = getattr(msg, "sender_id", None)
    if sid is not None and int(sid) == int(client_id):
        return "Mijoz"
    sender = getattr(msg, "sender", None)
    name = " ".join(x for x in (getattr(sender, "first_name", ""), getattr(sender, "last_name", "")) if x)
    return name or getattr(sender, "title", "") or "Aʼzo"


async def _fetch_group_lines(client: Any, chat: Any, client_id: int) -> List[str]:
    title = getattr(chat, "title", "?")
    try:
        last = list(await client.get_messages(chat, limit=5) or [])
    except Exception:
        logger.debug("[BIZ-GRP] %s oxirgi xabarlari oʻqilmadi", title, exc_info=True)
        return []
    try:
        own = list(await client.get_messages(chat, limit=3, from_user=client_id) or [])
    except Exception:
        own = []
    merged = {int(getattr(m, "id", i)): m for i, m in enumerate(last + own)}
    ordered = sorted(
        merged.values(),
        key=lambda m: (
            getattr(m, "date", None).timestamp() if isinstance(getattr(m, "date", None), datetime) else 0.0,
            int(getattr(m, "id", 0) or 0),
        ),
    )[-7:]
    out: List[str] = []
    for msg in ordered:
        body = (getattr(msg, "message", "") or "").strip()
        tag = media_tag(msg)
        text = f"{tag} {body}".strip() if (tag and body) else (body or tag)
        if text:
            out.append(f"[{title} | {_fmt_time(getattr(msg, 'date', None))}] {group_speaker(msg, client_id)}: {text[:320]}")
    return out


async def load_groups(client: Any, ctx: Any) -> bool:
    """Mijoz bilan umumiy guruhlar va ulardagi oxirgi yozishmalarni yuklash."""
    from telethon.tl.functions.messages import GetCommonChatsRequest

    common = await client(GetCommonChatsRequest(user_id=ctx.chat_id, max_id=0, limit=30))
    internal_ids = _internal_group_ids()
    raw_chats = [
        c for c in (getattr(common, "chats", None) or [])
        if not getattr(c, "broadcast", False) and not is_internal_group(c, internal_ids)
    ]
    if not raw_chats:
        return False
    chats = sorted(raw_chats, key=lambda c: rank_group(c, ctx.name, internal_ids))
    rows = [f"Umumiy guruhlar ({len(chats)} ta): " + ", ".join(getattr(c, "title", "?") for c in chats[:12])]
    for chat in chats[:GROUP_LIMIT]:
        rows.extend(await _fetch_group_lines(client, chat, ctx.chat_id))
    ctx.groups = rows
    return True
