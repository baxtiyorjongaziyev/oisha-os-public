"""“Umumiy tekshiruv” guruhidagi nom soʻrovlari (faqat oʻqish).

Sotuvchilar nomni asosan shu guruhning “Umumiy tekshiruv” boʻlimiga yozadi: baʼzan
`#tekshiruv Nom`, koʻpincha esa nom, faoliyat va @kappan_kappayo bilan, goh bitta, goh bir necha
xabarda, goh rasmda. Oisha buni oʻzi taniydi:

- soʻrov: jamoa aʼzosining (Kappanboydan boshqa) `#tekshiruv` yoki Kappanboy belgilangan xabari;
- unga tegishli xabarlar (reply, albom, yonidagi xabar) bitta soʻrov: `request_parts`;
- nom: matndan (`request_text`), matnda aniq boʻlmasa rasmdan (`photo_names`);
- javob berilgan: Kappanboy soʻrovning istalgan xabariga (yoki unga reply qilingan xabarga) reply
  qilgan yoki keyin nomning oʻzini (matnda yoki fayl nomida) yozgan. Rasmlarga alohida javob bersa,
  javobsiz qolgan rasmdagi nom roʻyxatda qoladi. Sotuvchi qayta soʻrasa, yangi javob kutiladi.
"""
from __future__ import annotations

import logging
import re
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional, Set

from src.private_identity import real_id, real_text
from src.services.core.name_checks.models import GENERAL, NameCheck, fold
from src.services.core.name_checks.request_parts import (
    EXPERT_TOPIC_ID,
    GENERAL_TOPIC_ID,
    aware as _aware,
    group_messages,
    reply_id,
    text_of,
)
from src.services.core.name_checks.request_text import TAG_RE

logger = logging.getLogger("NameCheckTekshiruvGroup")

__all__ = [
    "EXPERT_TOPIC_ID", "GENERAL_TOPIC_ID", "TEKSHIRUV_GROUP_ID", "answered_anchors", "build_requests",
    "group_pending", "merge_unique", "open_names", "open_requests", "photos_to_read",
    "reply_id", "text_of",
]

TEKSHIRUV_GROUP_ID = real_id(-1009000001016)
_INTERNAL = real_text("9000001016")
LOOKBACK_DAYS = 14
HISTORY_LIMIT = 600
_MAX_HOPS = 4
UNNAMED = "nomi yozilmagan"
UNNAMED_PHOTO = "nomi rasmda"
UNNAMED_VOICE = "nomi ovozli xabarda"
_NO_NAME = {UNNAMED, UNNAMED_PHOTO, UNNAMED_VOICE}

PhotoReader = Callable[[List[Any]], Awaitable[Dict[int, List[str]]]]


def link(message_id: int) -> str:
    return f"https://t.me/c/{_INTERNAL}/{int(message_id)}"


def kappan_mention() -> str:
    try:
        from src.services.core.crm.team_roster import find_staff

        member = find_staff(real_text("kappanboy"))
        if member and member.tg_username:
            return member.tg_username.lstrip("@").lower()
    except Exception:
        logger.debug("[TEKSHIRUV_GROUP] roster unavailable", exc_info=True)
    return real_text("kappan_kappayo")


def is_request(msg: Any, staff: Set[int], kappan_id: Optional[int], mention: str) -> bool:
    sender = getattr(msg, "sender_id", None)
    if sender not in staff or sender == kappan_id:
        return False
    text = text_of(msg)
    return bool(TAG_RE.search(text)) or f"@{mention}" in text.casefold()


def build_requests(
    messages: Iterable[Any], staff: Set[int], kappan_id: Optional[int], mention: str,
) -> List[Dict[str, Any]]:
    """Xabarlardan soʻrovlar: {anchor, members, msg, name, names, activity, photos, voice}."""
    return group_messages(
        messages,
        lambda m: is_request(m, staff, kappan_id, mention),
        lambda m: getattr(m, "sender_id", None) in staff and getattr(m, "sender_id", None) != kappan_id,
    )


def _mentioned(msg: Any, names: Iterable[str]) -> Set[str]:
    """Kappanboy xabarida (yoki fayl nomida) butun soʻz boʻlib yozilgan nomlar. Savol javob emas."""
    text = fold(f"{text_of(msg)} {getattr(getattr(msg, 'file', None), 'name', None) or ''}")
    if "?" in text:
        return set()
    return {n for n in names if len(n) >= 3 and re.search(rf"(?<!\w){re.escape(fold(n))}(?!\w)", text)}


def _asked_at(req: Dict[str, Any]) -> int:
    """Oxirgi marta soʻralgan xabar raqami: undan oldingi gaplar javob hisoblanmaydi."""
    return int(req["again"].id) if req["again"] is not None else 0


def request_key(req: Dict[str, Any]) -> str:
    return f"treq:{_asked_at(req) or req['anchor']}"


def _named_answers(loose: List[Any], requests: List[Dict[str, Any]]) -> Dict[int, List[tuple]]:
    """Reply qilinmagan javoblar: soʻrovdagi hamma nom keyinroq aytilgan boʻlsa."""
    found: Dict[int, List[tuple]] = {}
    for req in requests:
        after = max(_asked_at(req), int(req["msg"].id))
        said = [(msg, _mentioned(msg, req["names"])) for msg in loose if int(msg.id) > after]
        if req["names"] and set(req["names"]) <= set().union(*(names for _, names in said)):
            found[req["anchor"]] = [(req["anchor"], text_of(msg)) for msg, names in said if names]
    return found


def _kappan_replies(
    messages: Iterable[Any], requests: List[Dict[str, Any]], kappan_id: Optional[int],
) -> Dict[int, List[tuple]]:
    """Kappanboy javoblari: soʻrov -> [(qaysi xabarga, javob matni)], reply zanjiri orqali ham."""
    by_id = {int(m.id): m for m in messages}
    member_of = {mid: r["anchor"] for r in requests for mid in r["members"]}
    asked_at = {r["anchor"]: _asked_at(r) for r in requests}
    replies: Dict[int, List[tuple]] = {}
    loose: List[Any] = []
    for msg in by_id.values():
        if getattr(msg, "sender_id", None) != kappan_id:
            continue
        rid = reply_id(msg)
        for _ in range(_MAX_HOPS):
            if rid is None or rid in member_of:
                break
            parent = by_id.get(rid)
            rid = reply_id(parent) if parent is not None else None
        anchor = member_of.get(rid) if rid is not None else None
        if anchor is None:
            loose.append(msg)
        elif int(msg.id) > asked_at[anchor]:
            replies.setdefault(anchor, []).append((rid, text_of(msg)))
    return {**_named_answers(loose, requests), **replies}


def answered_anchors(messages: Iterable[Any], requests: List[Dict[str, Any]], kappan_id: Optional[int]) -> Set[int]:
    """Kappanboy hech boʻlmasa bitta xabariga reply qilgan soʻrovlar."""
    return set(_kappan_replies(messages, requests, kappan_id))


def _open_photos(req: Dict[str, Any], replies: List[tuple]) -> List[int]:
    """Javobsiz rasmlar. Kappanboy matnga javob bergan boʻlsa, hammasi javob berilgan."""
    targets = {rid for rid, _ in replies}
    if req["names"] or not targets <= set(req["photos"]):
        return []
    return [mid for mid in req["photos"] if mid not in targets]


def open_requests(
    messages: Iterable[Any], requests: List[Dict[str, Any]], kappan_id: Optional[int],
) -> tuple[List[Dict[str, Any]], Dict[int, List[tuple]]]:
    """Javob kutayotgan (yoki bir qism rasmi javobsiz) soʻrovlar va Kappanboy javoblari."""
    replies = _kappan_replies(messages, requests, kappan_id)
    waiting = [r for r in requests if r["anchor"] not in replies or _open_photos(r, replies[r["anchor"]])]
    return waiting, replies


def photos_to_read(messages: Iterable[Any], waiting: List[Dict[str, Any]]) -> List[Any]:
    """Nomi matnda aniq yozilmagan soʻrovlarning rasmli xabarlari, yangisi birinchi."""
    wanted = {mid for req in waiting if not req["names"] for mid in req["photos"]}
    return sorted((m for m in messages if m.id in wanted), key=lambda m: m.id, reverse=True)


def open_names(req: Dict[str, Any], replies: List[tuple], photo_names: Dict[int, List[str]]) -> Optional[List[str]]:
    """Javob kutayotgan nomlar. None: soʻrov yopilgan. []: ochiq, lekin nomi oʻqilmadi."""
    photos = _open_photos(req, replies) if replies else req["photos"]
    if replies and not photos:
        return None
    if req["names"]:
        return req["names"]
    answers = fold(" ".join(text for _, text in replies))
    done = {fold(n) for mid in req["photos"] if mid not in photos for n in photo_names.get(mid, [])}
    names: Dict[str, str] = {}
    for mid in photos:
        for name in photo_names.get(mid, []):
            if fold(name) not in done and fold(name) not in answers:
                names.setdefault(fold(name), name)
    if replies:
        return list(names.values()) or None  # qolgan rasm oʻqilmasa, qayta soʻralmaydi
    return list(names.values()) or ([req["name"]] if req["name"] else [])


def display_name(req: Dict[str, Any], names: List[str]) -> str:
    if names:
        return ", ".join(names)
    return UNNAMED_PHOTO if req["photos"] else UNNAMED_VOICE if req["voice"] else UNNAMED


async def group_pending(
    client: Any, kappan_id: Optional[int], now: datetime, done: Dict[str, Any],
    read_photos: Optional[PhotoReader] = None, answered: Optional[Set[str]] = None,
) -> List[NameCheck]:
    """“Umumiy tekshiruv” guruhidagi javob kutayotgan soʻrovlar. `read_photos` rasmdagi nomlarni beradi.

    `answered` berilsa, toʻliq javob berilgan soʻrovlar kaliti unga qoʻshiladi.
    """
    from src.services.core.name_checks.collector import _sender_label, _staff_ids

    since = _aware(now) - timedelta(days=LOOKBACK_DAYS)
    messages = []
    async for msg in client.iter_messages(TEKSHIRUV_GROUP_ID, limit=HISTORY_LIMIT):
        if _aware(msg.date) < since:
            break
        messages.append(msg)
    requests = build_requests(messages, _staff_ids(kappan_id or 0), kappan_id, kappan_mention())
    requests = [req for req in requests if request_key(req) not in done]
    waiting, replies = open_requests(messages, requests, kappan_id)
    if answered is not None:
        still_open = {req["anchor"] for req in waiting}
        answered.update(request_key(req) for req in requests if req["anchor"] not in still_open)
    unread = photos_to_read(messages, waiting)
    photo_names = await read_photos(unread) if read_photos and unread else {}
    items = []
    for req in waiting:
        names = open_names(req, replies.get(req["anchor"], []), photo_names)
        if names is None:
            continue
        msg = req["again"] or req["msg"]
        items.append(NameCheck(
            request_key(req), GENERAL, display_name(req, names),
            _sender_label(getattr(msg, "sender_id", None), ""), _aware(msg.date), link(_asked_at(req) or req["anchor"]),
            req["activity"],
        ))
    return items


def merge_unique(*lists: Iterable[NameCheck]) -> List[NameCheck]:
    """Bir xil nom ikki guruhda boʻlsa, eng eskisi qoladi.

    Tashlangan nusxaning kaliti qolganiga `|` bilan qoʻshiladi, shunda Kappanboy raqamini
    yozib “bajarildi” desa ikkalasi ham belgilanadi (`digest.mark_done` boʻlib saqlaydi).
    """
    best: Dict[str, NameCheck] = {}
    for item in sorted((i for lst in lists for i in lst), key=lambda i: i.since):
        same = item.key if item.name in _NO_NAME else f"{item.kind}:{fold(item.name)}"
        kept = best.get(same)
        best[same] = replace(kept, key=f"{kept.key}|{item.key}") if kept else item
    return list(best.values())
