"""@jonairobot: rahbar xodimni ishga oladi yoki ishdan boʻshatadi.

Faqat rahbar (``OWNER_ID``) buyruq beradi va tasdiqlaydi. Uch yoʻl bor:

1. Aniq ibora, shaxsiy chatda: "Aziza Karimova ishga kirdi, lavozimi sotuv menejeri,
   @aziza_jb" darhol bajariladi; "Aziza ishdan ketdi" tasdiq bilan.
2. Erkin gap, shaxsiy chatda: "Aziza bugundan bizda ishlaydi" — Oisha tushunib,
   "Tushundim: ..." deb tasdiq soʻraydi (ishga olishda ham).
3. Jamoa guruhiga yangi odam qoʻshilsa yoki xodim chiqsa, Oisha rahbardan
   "ishga oldikmi?" / "ishdan ketdimi?" deb soʻraydi (egasi, 2026-12-14: "Ikkalasi ham").

Boshqa chatdagi matn bu handlerlarga tushmaydi (filtr dekoratorda).
"""
from __future__ import annotations

import logging
import os
import secrets
import time
from typing import Any, Callable, Dict, Optional

from src.services.core.crm import staff_lifecycle as lifecycle
from src.services.core.crm.staff_intent import extract_staff_intent, looks_like_staff_message

logger = logging.getLogger("StaffHandler")

CONFIRM_TTL_SEC = 30 * 60
ASK_AGAIN_SEC = 24 * 3600
TRIGGER_RE = (
    r"(?is)^\s*(/ishga_ol|/bo.?shat|[^,\n]+?\s+ishga\s+(kirdi|olindi|qabul\s+qilindi)\b"
    r"|[^,\n]+?\s+ishdan\s+(ketdi|chiqdi|bo.?shatildi|bo.?shadi|haydaldi)\b)"
)
USAGE = (
    "Namuna:\n"
    "• <code>Aziza Karimova ishga kirdi, lavozimi sotuv menejeri, @aziza_jb</code>\n"
    "• <code>Aziza Karimova ishdan ketdi</code>"
)
ROLE_TITLES = {"seller": "Sotuv menejeri", "designer": "Dizayner", "marketing": "Marketing mutaxassisi",
               "other": ""}

_pending: Dict[str, Dict[str, Any]] = {}
_asked: Dict[tuple, float] = {}


def _new_token(kind: str, name: str, slug: str = "", cmd: Optional[lifecycle.StaffCommand] = None) -> str:
    now = time.time()
    for key in [k for k, v in _pending.items() if v["exp"] < now]:
        _pending.pop(key, None)
    token = secrets.token_hex(6)
    _pending[token] = {"kind": kind, "name": name, "slug": slug, "cmd": cmd, "exp": now + CONFIRM_TTL_SEC}
    return token


def _take_token(token: str) -> Optional[Dict[str, Any]]:
    item = _pending.pop(token, None)
    if item is None or item["exp"] < time.time():
        return None
    return item


def _actor(obj: Any) -> str:
    return f"tg:{getattr(getattr(obj, 'from_user', None), 'id', '')}"


def _describe_hire(cmd: lifecycle.StaffCommand) -> str:
    parts = [cmd.name, f"lavozimi {cmd.title}" if cmd.title else "lavozimi aytilmagan"]
    parts += [p for p in (cmd.tg_username, f"ID {cmd.tg_user_id}" if cmd.tg_user_id else "", cmd.phone) if p]
    return ", ".join(parts)


async def _ask_fire(message: Any, member: Any, answer_buttons: Any, intro: str = "") -> None:
    token = _new_token("fire", member.name, slug=member.slug)
    text = intro + "\n".join(lifecycle.fire_preview(member)) + "\n\nTasdiqlaysizmi? (30 daqiqa amal qiladi)"
    await message.answer(text, reply_markup=answer_buttons(token) if answer_buttons else None)


async def handle_staff_message(message: Any, *, answer_buttons: Any = None,
                               cmd: Optional[lifecycle.StaffCommand] = None, inferred: bool = False) -> None:
    cmd = cmd or lifecycle.parse_staff_command(getattr(message, "text", "") or "")
    if cmd is None:
        await message.answer(USAGE, parse_mode="HTML")
        return
    if cmd.kind == "hire" and not inferred:
        result = await lifecycle.apply_hire(cmd, actor=_actor(message))
        await message.answer("\n".join(result.lines))
        return
    if cmd.kind == "hire":
        token = _new_token("hire", cmd.name, cmd=cmd)
        text = f"Tushundim: {_describe_hire(cmd)} ishga kirdi.\nJamoaga qoʻshaymi?"
        await message.answer(text, reply_markup=answer_buttons(token) if answer_buttons else None)
        return
    found = lifecycle.resolve_for_fire(cmd.name)
    if not found.ok or found.member is None:
        await message.answer("\n".join(found.lines))
        return
    await _ask_fire(message, found.member, answer_buttons, "Tushundim: ishdan ketdi.\n" if inferred else "")


async def staff_intent_filter(message: Any, *, llm: Any = None) -> Any:
    """Aiogram filtri: erkin gapda xodim oʻzgarishi boʻlsa ``{"staff_cmd": ...}``."""
    text = getattr(message, "text", "") or ""
    if not looks_like_staff_message(text):
        return False
    cmd = await extract_staff_intent(text, llm=llm)
    return {"staff_cmd": cmd} if cmd else False


def _active_by(*, slug: str = "", uid: int = 0) -> Optional[Any]:
    """Faol xodimni aniq slug yoki Telegram ID boʻyicha (ism yoki telefon boʻlagi emas)."""
    for member in lifecycle.get_active_staff(include_owner=True):
        if (slug and member.slug == slug) or (uid and member.tg_user_id == uid):
            return member
    return None


def _seen_recently(kind: str, uid: int) -> bool:
    return time.time() - _asked.get((kind, uid), 0) < ASK_AGAIN_SEC


def _mark_asked(kind: str, uid: int) -> None:
    """Faqat xabar rahbarga yetib borgandan keyin: yuborish xato boʻlsa keyingi hodisada qayta soʻraladi."""
    _asked[(kind, uid)] = time.time()


async def handle_member_joined(message: Any, *, owner_id: int, role_buttons: Callable[[str], Any]) -> None:
    title = getattr(getattr(message, "chat", None), "title", "") or "jamoa guruhi"
    for user in getattr(message, "new_chat_members", None) or []:
        uid = int(getattr(user, "id", 0) or 0)
        if not uid or getattr(user, "is_bot", False) or uid == int(owner_id):
            continue
        if _active_by(uid=uid) is not None or _seen_recently("join", uid):
            continue
        name = " ".join(str(getattr(user, "full_name", "") or "").split()) or f"ID {uid}"
        handle = f"@{user.username}" if getattr(user, "username", None) else ""
        cmd = lifecycle.StaffCommand("hire", name, tg_username=handle, tg_user_id=uid)
        token = _new_token("hire", name, cmd=cmd)
        who = f"«{name}» {handle}".strip()
        text = f"{who} «{title}» guruhiga qoʻshildi.\nUni jamoaga ishga oldikmi? Lavozimini tanlang:"
        await message.bot.send_message(int(owner_id), text, reply_markup=role_buttons(token))
        _mark_asked("join", uid)


async def handle_member_left(message: Any, *, owner_id: int, answer_buttons: Callable[[str], Any]) -> None:
    user = getattr(message, "left_chat_member", None)
    uid = int(getattr(user, "id", 0) or 0)
    member = _active_by(uid=uid) if uid else None
    if member is None or member.role == "admin" or _seen_recently("left", uid):
        return
    title = getattr(getattr(message, "chat", None), "title", "") or "jamoa guruhi"
    token = _new_token("fire", member.name, slug=member.slug)
    text = (f"{member.name} «{title}» guruhidan chiqdi. Ishdan ketdimi?\n\n"
            + "\n".join(lifecycle.fire_preview(member)) + "\n\nTasdiqlaysizmi? (30 daqiqa amal qiladi)")
    await message.bot.send_message(int(owner_id), text, reply_markup=answer_buttons(token))
    _mark_asked("left", uid)


async def _apply(item: Dict[str, Any], callback: Any, role: str = "") -> str:
    if item["kind"] == "hire":
        cmd = item["cmd"]
        if role in ROLE_TITLES:
            cmd.title = ROLE_TITLES[role]
        result = await lifecycle.apply_hire(cmd, actor=_actor(callback))
        return "\n".join(result.lines)
    member = _active_by(slug=item["slug"])
    if member is None:
        return f"ℹ️ {item['name']} allaqachon roʻyxatda yoʻq."
    result = await lifecycle.apply_fire(member, actor=_actor(callback))
    return "\n".join(result.lines)


async def handle_staff_decision(callback: Any) -> None:
    pieces = str(getattr(callback, "data", "") or "").split(":")
    if len(pieces) not in (3, 4):
        await callback.answer()
        return
    decision, token = pieces[1], pieces[-1]
    role = pieces[2] if len(pieces) == 4 else ""
    item = _take_token(token)
    msg = getattr(callback, "message", None)
    if item is None:
        await callback.answer("Tasdiq muddati oʻtgan. Buyruqni qayta yozing.", show_alert=True)
        return
    if decision not in ("yes", "role"):
        await callback.answer("Bekor qilindi")
        if msg is not None:
            await msg.edit_text(f"❌ {item['name']}: hech narsa oʻzgarmadi.")
        return
    await callback.answer("Bajarilmoqda…")
    try:
        text = await _apply(item, callback, role)
    except Exception:
        logger.exception("[STAFF] amal xatosi: %s", item.get("name"))
        text = f"❌ {item['name']}: xato chiqdi, roʻyxatlarni tekshiring."
    if msg is not None:
        await msg.edit_text(text)


def team_group_ids() -> set[int]:
    from src.services.core.telegram_mcp.policy import TEAM_CHATS_ENV, parse_team_groups

    return {g for g in parse_team_groups(os.getenv(TEAM_CHATS_ENV)) if isinstance(g, int) and g < 0}


def register_staff_handlers(dp: Any, *, owner_id: int) -> None:
    if not owner_id:
        logger.warning("[STAFF] OWNER_ID yoʻq: xodim buyruqlari yoqilmadi")
        return
    from aiogram import F
    from aiogram.types import InlineKeyboardButton as Btn, InlineKeyboardMarkup as Kb

    def buttons(token: str) -> Any:
        return Kb(inline_keyboard=[[Btn(text="✅ Ha", callback_data=f"staff:yes:{token}"),
                                    Btn(text="❌ Yoʻq", callback_data=f"staff:no:{token}")]])

    def role_buttons(token: str) -> Any:
        rows = [[Btn(text="Sotuvchi", callback_data=f"staff:role:seller:{token}"),
                 Btn(text="Dizayner", callback_data=f"staff:role:designer:{token}")],
                [Btn(text="Marketing", callback_data=f"staff:role:marketing:{token}"),
                 Btn(text="Boshqa", callback_data=f"staff:role:other:{token}")],
                [Btn(text="❌ Xodim emas", callback_data=f"staff:no:{token}")]]
        return Kb(inline_keyboard=rows)

    owner_private = (F.from_user.id == int(owner_id)) & (F.chat.type == "private")
    teams = team_group_ids()

    @dp.message(owner_private, F.text.regexp(TRIGGER_RE))
    async def _staff_cmd(message: Any) -> None:
        await handle_staff_message(message, answer_buttons=buttons)

    @dp.message(owner_private, F.text, staff_intent_filter)
    async def _staff_free_text(message: Any, staff_cmd: Any) -> None:
        await handle_staff_message(message, answer_buttons=buttons, cmd=staff_cmd, inferred=True)

    @dp.message(F.new_chat_members, F.chat.id.in_(teams))
    async def _joined(message: Any) -> None:
        await handle_member_joined(message, owner_id=owner_id, role_buttons=role_buttons)

    @dp.message(F.left_chat_member, F.chat.id.in_(teams))
    async def _left(message: Any) -> None:
        await handle_member_left(message, owner_id=owner_id, answer_buttons=buttons)

    @dp.callback_query(F.data.startswith("staff:"), F.from_user.id == int(owner_id))
    async def _staff_decision(callback: Any) -> None:
        await handle_staff_decision(callback)
