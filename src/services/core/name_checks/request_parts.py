"""Bitta nom soʻroviga tegishli xabarlarni topish (faqat hisoblash, Telegramga murojaat yoʻq).

Nom koʻpincha `#tekshiruv` xabarida emas, yonidagi xabarda boʻladi: rasmli albom, forward,
bir vaqtda yuborilgan matn yoki reply. Qoidalar:

- faqat shu sotuvchining shu boʻlimdagi xabarlari olinadi;
- albom va bir vaqtda (5 soniya ichida) ketgan xabarlar doim bitta soʻrov;
- nomi yoʻq soʻrovga undan oldingi 5 daqiqa va keyingi 1 daqiqadagi egasiz xabar qoʻshiladi,
  ikki soʻrov talashsa, vaqti yaqinrogʻi oladi;
- boshqa soʻrov hech qachon qoʻshib yuborilmaydi;
- ekspertning xabariga reply qilib, yangi nom yoki rasm bermay uni belgilash oʻsha soʻrovni qayta
  soʻrash: `again`. Ekspertning gapi hech qachon nom deb olinmaydi.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional, Set

from src.services.core.name_checks.request_text import TAG_RE, is_ack, merge_texts, read_request

GENERAL_TOPIC_ID = 870
EXPERT_TOPIC_ID = 872
TOPIC_IDS = {1, GENERAL_TOPIC_ID, EXPERT_TOPIC_ID}
SPLIT_WINDOW = timedelta(minutes=15)
PING_WINDOW = timedelta(hours=24)  # nomsiz “@kappan_kappayo” oʻz xabariga reply boʻlsa
TOGETHER = timedelta(seconds=5)
BEFORE_WINDOW = timedelta(minutes=5)
AFTER_WINDOW = timedelta(minutes=1)
ASKED_WINDOW = timedelta(minutes=30)
ASK_MARK = "qaysi nomni tekshiramiz"  # Oishaning nom soʻragan savoli shu soʻzlar bilan taniladi
_MAX_NEARBY_TEXT = 40
_IMAGE_NAME_RE = re.compile(r"\.(?:png|jpe?g|webp)$", re.IGNORECASE)


def aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def text_of(msg: Any) -> str:
    return getattr(msg, "message", "") or ""


def reply_id(msg: Any) -> Optional[int]:
    """Haqiqiy reply raqami. Boʻlimning (topic) oʻziga “reply” hisoblanmaydi."""
    reply = getattr(msg, "reply_to", None)
    rid = getattr(reply, "reply_to_msg_id", None) if reply else None
    return int(rid) if rid and int(rid) not in TOPIC_IDS else None


def topic_of(msg: Any, by_id: Dict[int, Any]) -> Optional[int]:
    """Xabar boʻlimi. Reply uchun ota xabarlar orqali topiladi."""
    for _ in range(8):
        reply = getattr(msg, "reply_to", None)
        rid = getattr(reply, "reply_to_msg_id", None) if reply else None
        top = getattr(reply, "reply_to_top_id", None) if reply else None
        if top or not rid or int(rid) in TOPIC_IDS:
            return int(top or rid or 1)
        msg = by_id.get(int(rid))
        if msg is None:
            return None
    return None


def has_photo(msg: Any) -> bool:
    if getattr(msg, "web_preview", None) is not None:
        return False  # havolaning rasmi biriktirilgan rasm emas
    if getattr(msg, "photo", None):
        return True
    file = getattr(msg, "file", None)
    if not getattr(msg, "document", None) or file is None or getattr(msg, "sticker", None):
        return False
    mime = getattr(file, "mime_type", None) or ""
    return mime.startswith("image/") or bool(_IMAGE_NAME_RE.search(getattr(file, "name", None) or ""))


def _new(anchor: int, members: Set[int], msg: Any) -> Dict[str, Any]:
    return {"anchor": anchor, "members": members, "msg": msg, "again": None, "context": []}


def _linked(msg: Any, parent: Any) -> bool:
    """Xabar oʻz egasining oldingi xabarini davom ettiradimi."""
    if parent is None or getattr(parent, "sender_id", None) != getattr(msg, "sender_id", None):
        return False
    gap = aware(msg.date) - aware(parent.date)
    own = read_request(text_of(msg))
    if own.names and read_request(text_of(parent)).names:
        return False  # ikkalasida ham aniq nom bor: bu alohida soʻrov
    bare = not (own.guess or own.activity or TAG_RE.search(text_of(msg)) or has_photo(msg))
    return timedelta(0) <= gap <= (PING_WINDOW if bare else SPLIT_WINDOW)


def _asked_request(parent: Any, member_of: Dict[int, int]) -> Optional[int]:
    """Oisha nomini soʻragan xabarga javob boʻlsa, oʻsha soʻrov."""
    if parent is None or ASK_MARK not in text_of(parent).casefold():
        return None
    return member_of.get(reply_id(parent) or 0)


def _up_to_seller(msg: Any, by_id: Dict[int, Any], is_seller: Callable[[Any], bool]) -> Optional[Any]:
    """Reply zanjiridagi eng yaqin sotuvchi xabari: ekspert va bot xabarlari ustidan oʻtadi."""
    for _ in range(8):
        if msg is None or is_seller(msg):
            return msg
        msg = by_id.get(reply_id(msg) or 0)
    return None


def link_replies(
    by_id: Dict[int, Any], is_request: Callable[[Any], bool], is_seller: Callable[[Any], bool],
) -> List[Dict[str, Any]]:
    """Reply orqali bogʻlangan xabarlarni bitta soʻrovga yigʻadi."""
    requests: Dict[int, Dict[str, Any]] = {}
    member_of: Dict[int, int] = {}
    for msg in sorted(by_id.values(), key=lambda m: m.id):
        parent = by_id.get(reply_id(msg) or 0)
        split = _linked(msg, parent)
        anchor = member_of.get(parent.id) if split else _asked_request(parent, member_of)
        if anchor is not None and is_seller(msg) and _same_sender(msg, requests[anchor]["msg"]):
            requests[anchor]["members"].add(msg.id)
            member_of[msg.id] = anchor
            continue
        if not is_request(msg):
            continue
        source = _up_to_seller(parent, by_id, is_seller)
        asked = member_of.get(source.id) if source is not None and source is not parent else None
        if asked is not None and not read_request(text_of(msg)).names and not _name_like(msg):
            requests[asked]["members"].add(msg.id)
            requests[asked]["again"] = msg
            member_of[msg.id] = asked
            continue
        req = _new(parent.id if split else msg.id, {msg.id, parent.id} if split else {msg.id}, msg)
        if source is not None and not split:
            req["context"] = [text_of(source)]
        requests[req["anchor"]] = req
        member_of.update({mid: req["anchor"] for mid in req["members"]})
    return list(requests.values())


def _same_sender(a: Any, b: Any) -> bool:
    return getattr(a, "sender_id", None) == getattr(b, "sender_id", None)


def _claimed(requests: List[Dict[str, Any]]) -> Set[int]:
    return {mid for req in requests for mid in req["members"]}


def add_albums(by_id: Dict[int, Any], requests: List[Dict[str, Any]]) -> None:
    """Albomdagi bitta rasm soʻrovga kirsa, qolganlari ham kiradi."""
    taken = _claimed(requests)
    for req in requests:
        groups = {getattr(by_id[mid], "grouped_id", None) for mid in req["members"]} - {None}
        for msg in by_id.values():
            if getattr(msg, "grouped_id", None) in groups and msg.id not in taken and _same_sender(msg, req["msg"]):
                req["members"].add(msg.id)
                taken.add(msg.id)


def _needs_name(req: Dict[str, Any], by_id: Dict[int, Any]) -> bool:
    members = [by_id[mid] for mid in req["members"]]
    return not merge_texts(text_of(m) for m in members).guess and not any(has_photo(m) for m in members)


def _name_like(msg: Any) -> bool:
    """Rasm, ovoz yoki nomga oʻxshagan qisqa matn (savol yoki “xoʻp” emas)."""
    text = text_of(msg)
    if has_photo(msg) or getattr(msg, "voice", None):
        return True
    guess = read_request(text).guess
    return bool(guess) and len(guess) <= _MAX_NEARBY_TEXT and "?" not in text and not is_ack(text)


def _nearby_gap(
    msg: Any, req: Dict[str, Any], by_id: Dict[int, Any], needs_name: bool, asked: Dict[int, datetime],
) -> Optional[timedelta]:
    """Xabar shu soʻrovga qoʻshilsa, vaqt oraligʻi; aks holda None."""
    if not _same_sender(msg, req["msg"]) or topic_of(msg, by_id) != topic_of(req["msg"], by_id):
        return None
    when = aware(msg.date)
    first, last = (f(aware(by_id[mid].date) for mid in req["members"]) for f in (min, max))
    gap = max(first - when, when - last, timedelta(0))
    if gap <= TOGETHER:
        return gap
    if not needs_name or not _name_like(msg):
        return None
    asked_at = asked.get(req["anchor"])
    if asked_at and asked_at <= when <= asked_at + ASKED_WINDOW:
        return when - asked_at
    return gap if gap <= (BEFORE_WINDOW if when < first else AFTER_WINDOW) else None


def _asked_times(by_id: Dict[int, Any], requests: List[Dict[str, Any]]) -> Dict[int, datetime]:
    member_of = {mid: req["anchor"] for req in requests for mid in req["members"]}
    return {
        member_of[reply_id(m)]: aware(m.date) for m in by_id.values()
        if reply_id(m) in member_of and ASK_MARK in text_of(m).casefold()
    }


def add_nearby(
    by_id: Dict[int, Any], requests: List[Dict[str, Any]], is_request: Callable[[Any], bool],
) -> None:
    """Reply qilinmagan yon xabarlar. Har xabar koʻpi bilan bitta soʻrovga tushadi."""
    needs = {req["anchor"]: _needs_name(req, by_id) for req in requests}
    asked, taken = _asked_times(by_id, requests), _claimed(requests)
    found: List[tuple] = []
    for msg in by_id.values():
        if msg.id in taken or reply_id(msg) is not None or is_request(msg):
            continue
        gaps = [(gap, req["anchor"]) for req in requests
                if (gap := _nearby_gap(msg, req, by_id, needs[req["anchor"]], asked)) is not None]
        if gaps:
            found.append((*min(gaps), msg.id))
    by_anchor = {req["anchor"]: req for req in requests}
    text_taken: Set[int] = set()
    for gap, anchor, mid in sorted(found):
        # Uzoqroqdagi matnlardan faqat eng yaqini: eski suhbat nom boʻlib qoʻshilmasin
        if gap > TOGETHER and text_of(by_id[mid]) and not has_photo(by_id[mid]):
            if anchor in text_taken:
                continue
            text_taken.add(anchor)
        by_anchor[anchor]["members"].add(mid)


def describe(req: Dict[str, Any], by_id: Dict[int, Any]) -> Dict[str, Any]:
    """Soʻrovning nomlari, faoliyati va rasmlarini yozib qoʻyadi."""
    members = [by_id[mid] for mid in sorted(req["members"])]
    text = merge_texts([text_of(m) for m in members])
    context = merge_texts(req.pop("context"))
    req["names"] = text.names
    req["name"] = ", ".join(text.names) or text.guess or context.guess
    req["activity"] = text.activity
    req["photos"] = [m.id for m in members if has_photo(m)]
    req["voice"] = any(getattr(m, "voice", None) for m in members)
    return req


def group_messages(
    messages: Iterable[Any], is_request: Callable[[Any], bool], is_seller: Callable[[Any], bool],
) -> List[Dict[str, Any]]:
    by_id = {int(m.id): m for m in messages}
    requests = link_replies(by_id, is_request, is_seller)
    add_albums(by_id, requests)
    add_nearby(by_id, requests, is_request)
    add_albums(by_id, requests)
    return [describe(req, by_id) for req in requests]
