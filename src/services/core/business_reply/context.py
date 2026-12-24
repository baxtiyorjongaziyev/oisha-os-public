"""Mijoz haqida 360° kontekst: yozishma tarixi, telefon, amoCRM, zapis transkriptlari, umumiy guruhlar.

Har bir manba alohida va vaqt chegarasi bilan oʻqiladi. Bittasi yiqilsa qolganlari ishlayveradi,
hech qachon istisno tashqariga chiqmaydi. Telethon qismlari faqat userbot aynan Business
ulangan akkaunt (owner) boʻlsa ishlaydi, aks holda boshqa akkauntning chatlari aralashib ketadi.
"""
from __future__ import annotations

import asyncio
import logging
import re
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Deque, Dict, List, Optional, Tuple

from src.services.core.business_reply import calls as calls_mod
from src.services.core.business_reply import crm_context as crm_mod
from src.services.core.business_reply import groups as groups_mod
from src.services.core.business_reply import pricing as pricing_mod
from src.services.core.staff_schedule import WEEKDAY_NAMES
from src.time_utils import get_local_now

logger = logging.getLogger(__name__)

HISTORY_LIMIT = 40
SOURCE_TIMEOUT = 12.0
CALLS_TIMEOUT = 45.0
MAX_CHATS = 500
_PHONE_CANDIDATE_RE = re.compile(r"(?:\+?998[\s\-()]*)?(?:\d[\s\-()]*){9,12}")
_MEMORY: "OrderedDict[int, Deque[Tuple[float, str, str]]]" = OrderedDict()
_mentions_username = crm_mod.mentions_username


@dataclass
class ClientContext:
    chat_id: int
    name: str = ""
    username: str = ""
    phone: str = ""
    history: List[str] = field(default_factory=list)
    groups: List[str] = field(default_factory=list)
    crm: List[str] = field(default_factory=list)
    calls: List[str] = field(default_factory=list)
    style: List[str] = field(default_factory=list)
    lessons: List[str] = field(default_factory=list)
    lead_ids: List[int] = field(default_factory=list)
    owner_replied_last: bool = False
    newer_incoming: bool = False
    history_verified: bool = False
    attachments: list = field(default_factory=list, repr=False)
    sources: List[str] = field(default_factory=list)

    def to_prompt(self) -> str:
        unknown = "nomaʼlum"
        handle = f" (@{self.username})" if self.username else ""
        phone = f"+{self.phone}" if self.phone else unknown
        now = get_local_now()
        parts = [f"Hozir: {WEEKDAY_NAMES[now.weekday()]}, {now:%d.%m.%Y %H:%M} (Toshkent)",
                 f"Mijoz: {self.name or unknown}{handle}, tel: {phone}"]
        for title, rows in (
            ("Jon Branding narxlari (rasmiy roʻyxat, faqat shundan ayt)", [pricing_mod.price_list()]),
            ("amoCRM (kontakt, bitim, vazifa va izohlar)", self.crm),
            ("amoCRM qoʻngʻiroq zapislari va transkripsiyalari", self.calls),
            ("Umumiy Telegram guruhlar va u yerda oxirgi deyilgan gaplar", self.groups),
            ("Shu chatdagi yozishmalar tarixi (eskidan yangiga; Men = Baxtiyorjon)", self.history),
            ("Baxtiyorjonning oʻxshash holatlardagi haqiqiy javoblari (faqat uslub, mazmunini koʻchirma)", self.style),
            ("Oldingi xatolarim: mening taklifim va Baxtiyorjonning aslida yozgani (farqdan oʻrgan)", self.lessons),
        ):
            parts.append(f"\n## {title}\n" + ("\n".join(rows) if rows else "maʼlumot yoʻq"))
        return "\n".join(parts)


def record_message(chat_id: int, who: str, text: str, ts: Optional[float] = None) -> None:
    """Business oqimidagi xabarni xotiraga yozish (userbot tarixini oʻqiy olmasa zaxira)."""
    if not text:
        return
    key = int(chat_id)
    buf = _MEMORY.pop(key, None) or deque(maxlen=HISTORY_LIMIT)
    buf.append((float(ts or datetime.now(timezone.utc).timestamp()), who, text[:1000]))
    _MEMORY[key] = buf
    while len(_MEMORY) > MAX_CHATS:
        _MEMORY.popitem(last=False)


def _memory_rows(chat_id: int) -> List[Tuple[float, str, str]]:
    return sorted(_MEMORY.get(int(chat_id)) or [], key=lambda row: int(row[0]))


def _fmt_time(value: Any) -> str:
    if isinstance(value, (int, float)) and value > 0:
        value = datetime.fromtimestamp(value, timezone.utc)
    if isinstance(value, datetime):
        from src.time_utils import get_local_now

        return value.astimezone(get_local_now().tzinfo).strftime("%d.%m %H:%M")
    return ""


def _digits(phone: str) -> str:
    return re.sub(r"\D+", "", str(phone or ""))


async def _guard(coro: Any, label: str, ctx: ClientContext, timeout: float = SOURCE_TIMEOUT) -> Any:
    try:
        result = await asyncio.wait_for(coro, timeout)
        if result is not False and result is not None:
            ctx.sources.append(label)
        return result
    except Exception as exc:
        logger.info("[BIZ-CTX] %s oʻqilmadi: %s", label, type(exc).__name__)
        return None


async def _owner_client(owner_id: int) -> Optional[Any]:
    """Userbot owner akkauntining oʻzi boʻlsa, Telethon klientini qaytaradi."""
    try:
        from src.context import app_ctx

        client = getattr(app_ctx, "client", None)
        if client is None or not owner_id:
            return None
        me = await asyncio.wait_for(client.get_me(), 8)
        return client if int(getattr(me, "id", 0) or 0) == int(owner_id) else None
    except Exception:
        logger.debug("[BIZ-CTX] userbot topilmadi", exc_info=True)
        return None


def _compute_freshness(
    ctx: ClientContext, top: Any, message_id: int, message_date: int, client_text: str
) -> None:
    top_id = int(getattr(top, "id", 0) or 0)
    top_dt = getattr(top, "date", None)
    top_ts = top_dt.timestamp() if isinstance(top_dt, datetime) else 0.0
    top_out = bool(getattr(top, "out", False))
    top_text = (getattr(top, "message", "") or "").strip()

    if message_date > 0 and top_ts > 0 and top_ts < float(message_date) - 5.0:
        ctx.history_verified = False
        ctx.owner_replied_last = False
        ctx.newer_incoming = False
        return
    if message_id > 0 and top_id > 0:
        ctx.history_verified = top_id >= message_id
        newer = top_id > message_id
        ctx.owner_replied_last = newer and top_out
        ctx.newer_incoming = newer and not top_out
        return
    if message_date > 0:
        ctx.history_verified = top_ts >= float(message_date) - 2.0
        ctx.owner_replied_last = top_out and top_ts >= float(message_date)
        ctx.newer_incoming = (not top_out) and top_ts > float(message_date) and top_text != client_text.strip()


async def _load_history(
    client: Any, ctx: ClientContext, message_id: int, message_date: int = 0, client_text: str = ""
) -> bool:
    msgs = list(await client.get_messages(ctx.chat_id, limit=HISTORY_LIMIT) or [])
    by_id = {int(getattr(m, "id", 0) or 0): m for m in msgs if getattr(m, "id", None)}
    rows: List[str] = []
    for msg in reversed(msgs):
        body = (getattr(msg, "message", "") or "").strip()
        tag = groups_mod.media_tag(msg)
        text = f"{tag} {body}".strip() if (tag and body) else (body or tag)
        if not text:
            continue
        reply_id = getattr(getattr(msg, "reply_to", None), "reply_to_msg_id", None)
        if reply_id and int(reply_id) in by_id:
            quoted = (getattr(by_id[int(reply_id)], "message", "") or "").strip()[:80]
            if quoted:
                text = f'(javoban: "{quoted}") {text}'
        who = "Men" if getattr(msg, "out", False) else "Mijoz"
        rows.append(f"[{_fmt_time(getattr(msg, 'date', None))}] {who}: {text[:600]}")

    if msgs:
        _compute_freshness(ctx, msgs[0], message_id, message_date, client_text)
    if client_text and (not rows or client_text[:80] not in rows[-1]):
        rows.append(f"[{_fmt_time(message_date or datetime.now(timezone.utc))}] Mijoz: {client_text[:600]}")
    if message_date and ctx.history_verified:
        from .negotiation import candidates

        ctx.attachments = candidates(msgs, ctx.chat_id, message_id)
    ctx.history = rows
    return True


async def _load_profile(client: Any, ctx: ClientContext) -> bool:
    entity = await client.get_entity(ctx.chat_id)
    ctx.phone = ctx.phone or _digits(getattr(entity, "phone", "") or "")
    ctx.username = ctx.username or (getattr(entity, "username", "") or "")
    full = " ".join(x for x in (getattr(entity, "first_name", ""), getattr(entity, "last_name", "")) if x)
    ctx.name = ctx.name or full
    return True


_SELF_PHONE_MARKERS = ("mening raqam", "raqamim", "nomerim", "telefonim", "мой номер", "tel:", "тел:")


def _extract_history_phone_info(history: List[str]) -> Tuple[str, bool]:
    from src.services.core.crm.tg_amo_bridge.analyzer import is_internal_team_phone, normalize_uz_phone

    for row in reversed(history):
        if "] Mijoz:" not in row and not row.lstrip().startswith("Mijoz:"):
            continue
        body = row.split("Mijoz:", 1)[-1].strip()
        low = body.lower().replace("\u0027", "\u02bb")
        for match in _PHONE_CANDIDATE_RE.findall(body):
            norm = normalize_uz_phone(match)
            if norm and not is_internal_team_phone(norm):
                stripped = _PHONE_CANDIDATE_RE.sub("", body).strip(" .,:;!?-")
                self_claimed = (not stripped) or any(m in low for m in _SELF_PHONE_MARKERS)
                return norm, self_claimed
    return "", False


def _extract_history_phone(history: List[str]) -> str:
    return _extract_history_phone_info(history)[0]


async def _load_db_links_and_history(db: Any, ctx: ClientContext) -> Tuple[Optional[int], Optional[int]]:
    from src.services.api_server.helpers import _maybe_await

    if db is None:
        return None, None
    linked_cid: Optional[int] = None
    linked_lid: Optional[int] = None
    try:
        from src.services.core.crm.tg_amo_bridge.store import MessageStore

        pool = getattr(db, "pool", None)
        link = await MessageStore(pool=pool).get_chat_link(ctx.chat_id) if pool is not None else None
        if link is None and hasattr(db, "get_connection"):
            conn = await _maybe_await(db.get_connection())
            cur = await _maybe_await(conn.execute(
                "SELECT phone, username, linked_contact_id, linked_lead_id "
                "FROM tg_amo_chat_links WHERE tg_user_id = ? LIMIT 1",
                (int(ctx.chat_id),),
            ))
            row = await _maybe_await(cur.fetchone())
            if row:
                link = (
                    row if isinstance(row, dict)
                    else {"phone": row[0], "username": row[1], "linked_contact_id": row[2], "linked_lead_id": row[3]}
                )
        if link:
            ctx.phone = ctx.phone or _digits(link.get("phone") or "")
            ctx.username = ctx.username or str(link.get("username") or "").lstrip("@")
            linked_cid = int(link["linked_contact_id"]) if link.get("linked_contact_id") else None
            linked_lid = int(link["linked_lead_id"]) if link.get("linked_lead_id") else None
    except Exception:
        logger.debug("[BIZ-CTX] tg_amo_chat_links mavjud emas", exc_info=True)

    if not ctx.phone and hasattr(db, "get_user_info"):
        info = await _maybe_await(db.get_user_info(ctx.chat_id)) or {}
        ctx.phone = ctx.phone or _digits(info.get("phone") or "")
    if not ctx.history and hasattr(db, "get_recent_messages"):
        recent = await _maybe_await(db.get_recent_messages(ctx.chat_id, limit=20)) or []
        db_rows = [
            f"{'Men' if it.get('role') == 'model' else 'Mijoz'}: {str((it.get('parts') or [{}])[0].get('text', '')).strip()[:500]}"
            for it in recent
            if (it.get("parts") or [{}])[0].get("text", "").strip()
        ]
        if db_rows:
            ctx.history = db_rows
            ctx.sources.append("db_tarix")
    return linked_cid, linked_lid


async def _load_crm(
    ctx: ClientContext,
    linked_cid: Optional[int] = None,
    linked_lid: Optional[int] = None,
    history_phone: str = "",
    history_phone_self_claimed: bool = False,
) -> Tuple[List[int], List[Dict[str, Any]]]:
    from src.services.api_server.helpers import _get_amocrm_instance

    return await crm_mod.load_crm_for_context(
        _get_amocrm_instance(),
        ctx,
        linked_cid,
        linked_lid,
        history_phone=history_phone,
        history_phone_self_claimed=history_phone_self_claimed,
    )


async def _load_calls(
    ctx: ClientContext, lead_ids: List[int], crm_notes: Optional[List[Dict[str, Any]]] = None
) -> bool:
    from src.services.api_server.helpers import _get_amocrm_instance, _get_db_instance, _maybe_await

    db = await _maybe_await(_get_db_instance())
    amo = _get_amocrm_instance() if crm_notes is not None else None
    ctx.calls = await calls_mod.load_call_context(
        db=db, amo=amo, phone=ctx.phone, lead_ids=lead_ids, crm_notes=crm_notes or []
    )
    return bool(ctx.calls)


async def _start_style_harvest(client: Any) -> None:
    from src.services.core.business_reply import style_memory

    await style_memory.ensure_harvest(client)


async def awaits_answer(chat_id: int, *, owner_id: int) -> bool:
    """Oxirgi gapimiz savol yoki taklifmidi: shunda mijozning «ha», «xop» degani ham javob."""
    last = ""
    client = await _owner_client(owner_id)
    if client is not None:
        try:
            recent = await asyncio.wait_for(client.get_messages(int(chat_id), limit=6), 6)
            last = next((getattr(m, "message", "") or "" for m in recent or [] if getattr(m, "out", False)), "")
        except Exception:
            logger.info("[BIZ-CTX] oxirgi gapimiz oʻqilmadi", exc_info=True)
    last = last or next((text for _, who, text in reversed(_memory_rows(chat_id)) if who == "Men"), "")
    return "?" in last


async def still_latest(chat_id: int, *, owner_id: int, message_id: int, expected_text: str = "") -> bool:
    """Yuborishdan oldin: egasi javob bermagan va mijoz yangi xabar yozmaganmi."""
    client = await _owner_client(owner_id)
    if client is None:
        rows = _memory_rows(chat_id)
        return bool(rows) and rows[-1][1] == "Mijoz" and rows[-1][2] == (expected_text or rows[-1][2])
    ctx = ClientContext(chat_id=int(chat_id))
    await _guard(_load_history(client, ctx, message_id), "qayta tekshiruv", ctx)
    if "qayta tekshiruv" not in ctx.sources:
        return False
    return ctx.history_verified and not (ctx.owner_replied_last or ctx.newer_incoming)


async def gather(
    chat_id: int,
    *,
    owner_id: int,
    name: str = "",
    username: str = "",
    message_id: int = 0,
    message_date: int = 0,
    client_text: str = "",
) -> ClientContext:
    """Barcha manbalardan mijoz kontekstini yigʻish. Hech qachon istisno chiqarmaydi."""
    from src.services.api_server.helpers import _get_db_instance, _maybe_await

    ctx = ClientContext(chat_id=int(chat_id), name=name, username=username.lstrip("@"))
    client = await _owner_client(owner_id)
    if client is not None:
        await _guard(_start_style_harvest(client), "uslub", ctx)
        await _guard(_load_profile(client, ctx), "profil", ctx)
        await asyncio.gather(
            _guard(_load_history(client, ctx, message_id, message_date, client_text), "tarix", ctx),
            _guard(groups_mod.load_groups(client, ctx), "guruhlar", ctx),
        )
    if not ctx.history and _MEMORY.get(ctx.chat_id):
        rows = _memory_rows(ctx.chat_id)
        ctx.history = [f"[{_fmt_time(ts)}] {who}: {text}" for ts, who, text in rows]
        ctx.owner_replied_last = rows[-1][1] == "Men"
        ctx.sources.append("xotira")

    db = await _maybe_await(_get_db_instance())
    linked_cid, linked_lid = await _guard(_load_db_links_and_history(db, ctx), "db_aloqa", ctx) or (None, None)
    history_phone, self_claimed = ("", False) if ctx.phone else _extract_history_phone_info(ctx.history)

    crm_res = await _guard(
        _load_crm(ctx, linked_cid, linked_lid, history_phone, self_claimed), "amocrm", ctx
    )
    lead_ids, crm_notes = crm_res if crm_res else ([], [])
    ctx.lead_ids = [int(x) for x in lead_ids if x]
    await _guard(_load_calls(ctx, lead_ids, crm_notes), "qoʻngʻiroqlar", ctx, timeout=CALLS_TIMEOUT)
    return ctx
