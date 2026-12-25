"""Hamroh: @jonairobot ichki guruhlarda jim kuzatadi va faqat murojaat qilinganda javob beradi.

- Kuzatuv: aiogram ``message`` outer-middleware — jamoa guruhidagi a'zolar matnini
  ``jamoa_xabarlar`` ga yozadi va boshqa handlerlarga xalaqit bermaydi (hech qachon xato tashlamaydi).
- Javob: xabarda ``@bot`` bo'lsa yoki bot xabariga reply qilinsa. Buyruqlar (``/...``),
  boshqa botlar, quiet-hours (23:00–07:00) va tezlik chegarasi (``ReplyLimiter``) javobsiz qoladi.
- Moliya guruhi: xabarlar saqlanmaydi va bot xabariga oddiy reply javobsiz qoladi (u Hisobchiga
  toʻlov izohi boʻlishi mumkin). Faqat ism yoki @bot bilan chaqirilganda javob beriladi.

Eslatma: botga guruhdagi oddiy xabarlar kelishi uchun u guruh admini bo'lishi yoki
BotFather'da Group Privacy o'chirilgan bo'lishi kerak.
"""
from __future__ import annotations

import logging
import time
from typing import Any, Awaitable, Callable, Optional

from src.services.core.attendance import group_answer
from src.services.core.jamoa_ritm import facts as hamroh_facts
from src.services.core.jamoa_ritm.brain import HamrohBrain
from src.services.core.jamoa_ritm.config import JamoaConfig, load_config
from src.services.core.jamoa_ritm.guard import ReplyLimiter, extract_question, is_addressed
from src.services.core.jamoa_ritm.store import ROLE_HAMROH, ROLE_MEMBER, JamoaStore
from src.services.core.jamoa_ritm.texts import REPLY_HINT as _RITM_PROMPT_MARK
from src.services.core.team_pulse import collect_team_pulse, finance_group_id, internal_group_ids
from src.utils.telegram_text import reply_formatted

logger = logging.getLogger(__name__)

CONTEXT_SECONDS = 24 * 3600
CONTEXT_LIMIT = 60
EMPTY_MENTION_REPLY = "Ha, shu yerdaman. Nima yordam kerak?"
FAILURE_REPLY = "Javob berolmadim, menda xato chiqdi. Birozdan keyin yana soʻrang."
ADMINS_TTL_SECONDS = 600


def _display_name(user: Any) -> str:
    return (
        getattr(user, "full_name", None)
        or getattr(user, "first_name", None)
        or getattr(user, "username", None)
        or "A'zo"
    )


def _text_of(message: Any) -> str:
    text = getattr(message, "text", None) or getattr(message, "caption", None) or ""
    if text:
        return text
    contact = getattr(message, "contact", None)
    if contact is not None:
        parts = [getattr(contact, "first_name", "") or "", getattr(contact, "last_name", "") or ""]
        full_name = " ".join(p.strip() for p in parts if p and p.strip())
        phone = getattr(contact, "phone_number", "") or ""
        if full_name or phone:
            return f"[Kontakt: {full_name} {phone}]".strip()
    return ""


def _sent_ts(message: Any) -> Optional[int]:
    """Telegram yuborgan vaqt: kechikib kelgan xabar lentada oʻz oʻrnida tursin."""
    sent = getattr(message, "date", None)
    return int(sent.timestamp()) if sent is not None else None


def _default_quiet_check() -> bool:
    from src.time_utils import is_quiet_hours

    return is_quiet_hours()


class HamrohService:
    def __init__(
        self,
        cfg: JamoaConfig,
        store: JamoaStore,
        brain: HamrohBrain,
        limiter: Optional[ReplyLimiter] = None,
        quiet_check: Callable[[], bool] = _default_quiet_check,
        pulse_fn: Optional[Callable[[JamoaStore], Awaitable[str]]] = None,
        extra_group_ids: Optional[set[int]] = None,
        finance_id: Optional[int] = None,
        facts_fn: Optional[Callable[..., Awaitable[tuple[str, set[str]]]]] = None,
        amocrm_getter: Optional[Callable[[], Any]] = None,
        attendance_fn: Optional[Callable[[str, int], Awaitable[str]]] = None,
    ):
        self.cfg = cfg
        self.store = store
        self.brain = brain
        self.limiter = limiter or ReplyLimiter()
        self.quiet_check = quiet_check
        self.pulse_fn = pulse_fn
        self.group_ids = {cfg.group_id, *(extra_group_ids or ())}
        self.finance_id = finance_id
        self.facts_fn = facts_fn
        self.amocrm_getter = amocrm_getter
        self.attendance_fn = attendance_fn
        self._admins: dict[int, tuple[float, list[dict]]] = {}

    def _from_member(self, message: Any) -> bool:
        chat = getattr(message, "chat", None)
        user = getattr(message, "from_user", None)
        return (
            chat is not None
            and getattr(chat, "id", None) in self.group_ids
            and user is not None
            and not getattr(user, "is_bot", False)
        )

    def _is_finance(self, message: Any) -> bool:
        return self.finance_id is not None and message.chat.id == self.finance_id

    async def observe(self, message: Any) -> None:
        if not self._from_member(message) or self._is_finance(message):
            return
        try:
            await self.store.save_message(
                chat_id=message.chat.id,
                message_id=getattr(message, "message_id", None),
                user_id=message.from_user.id,
                user_name=_display_name(message.from_user),
                text=_text_of(message),
                role=ROLE_MEMBER,
                ts=_sent_ts(message),
            )
        except Exception:
            logger.error("[HAMROH] Xabar xotiraga yozilmadi.", exc_info=True)
        try:
            await self.store.save_member(
                chat_id=message.chat.id,
                user_id=message.from_user.id,
                full_name=_display_name(message.from_user),
                username=getattr(message.from_user, "username", None) or "",
                ts=_sent_ts(message),
            )
        except Exception:
            logger.warning("[HAMROH] Aʼzo yozilmadi.", exc_info=True)

    async def _chat_admins(self, message: Any) -> list[dict]:
        """Guruh adminlari (Bot API) — 10 daqiqa kesh. Xatoda boʻsh roʻyxat."""
        chat_id = message.chat.id
        cached = self._admins.get(chat_id)
        if cached and time.monotonic() - cached[0] < ADMINS_TTL_SECONDS:
            return cached[1]
        admins: list[dict] = []
        try:
            for member in await message.bot.get_chat_administrators(chat_id):
                user = getattr(member, "user", None)
                if user is None or getattr(user, "is_bot", False):
                    continue
                admins.append({
                    "user_id": user.id,
                    "full_name": _display_name(user),
                    "username": getattr(user, "username", None) or "",
                })
        except Exception:
            logger.debug("[HAMROH] Adminlar roʻyxati olinmadi.", exc_info=True)
            return cached[1] if cached else []  # xato natija keshga yozilmaydi
        self._admins[chat_id] = (time.monotonic(), admins)
        return admins

    async def _members(self, message: Any) -> list[dict]:
        people: list[dict] = []
        for user in (
            getattr(message, "from_user", None),
            getattr(getattr(message, "reply_to_message", None), "from_user", None),
        ):
            if user is not None and not getattr(user, "is_bot", False):
                people.append({
                    "user_id": user.id,
                    "full_name": _display_name(user),
                    "username": getattr(user, "username", None) or "",
                })
        people.extend(await self._chat_admins(message))
        try:
            # Faqat shu guruh aʼzolari: boshqa guruhdagi odam bu yerda belgilanmasin.
            people.extend(await self.store.members([message.chat.id]))
        except Exception:
            logger.debug("[HAMROH] Aʼzolar oʻqilmadi.", exc_info=True)
        return people

    async def _facts(self, message: Any, question: str) -> tuple[str, Optional[set[str]]]:
        """Ishonchli manbalar bloki va ruxsat etilgan usernameʼlar (manba yoʻq boʻlsa ``None``)."""
        if self.facts_fn is None:
            return "", None
        try:
            amocrm = self.amocrm_getter() if self.amocrm_getter else None
            return await self.facts_fn(question, await self._members(message), amocrm=amocrm)
        except Exception:
            logger.error("[HAMROH] Faktlar yigʻilmadi.", exc_info=True)
            return "", set()

    async def _attendance(self, message: Any, question: str) -> str:
        """Davomat soʻralganda bazadagi holat; xato boʻlsa javob baribir yoziladi."""
        if self.attendance_fn is None:
            return ""
        try:
            return await self.attendance_fn(question, message.from_user.id)
        except Exception:
            logger.error("[HAMROH] Davomat olinmadi.", exc_info=True)
            return ""

    async def is_for_me(self, message: Any) -> bool:
        if not self._from_member(message):
            return False
        me = await message.bot.me()
        reply = getattr(message, "reply_to_message", None)
        reply_user = getattr(reply, "from_user", None) if reply is not None else None
        text = _text_of(message)
        if (
            reply_user is not None
            and getattr(reply_user, "id", None) == getattr(me, "id", None)
            and _RITM_PROMPT_MARK in (_text_of(reply) or "")
            and f"@{getattr(me, 'username', '') or ''}".lower() not in text.lower()
        ):
            # Ritm savoliga (ertalab/kechki) reply — bu hisobot, Hamroh javob bermaydi
            return False
        return is_addressed(
            _text_of(message),
            bot_username=getattr(me, "username", None),
            bot_id=getattr(me, "id", None),
            reply_to_user_id=None if self._is_finance(message) else getattr(reply_user, "id", None),
        )

    async def respond(self, message: Any) -> Optional[str]:
        if self.quiet_check():
            logger.info("[HAMROH] Quiet-hours: javob berilmadi.")
            return None
        if not self.limiter.allow(message.from_user.id):
            logger.info("[HAMROH] Tezlik chegarasi: javob berilmadi.")
            return None
        me = await message.bot.me()
        question = extract_question(_text_of(message), getattr(me, "username", None))
        if question:
            since = int(time.time()) - CONTEXT_SECONDS
            context = await self.store.recent_messages(message.chat.id, since, limit=CONTEXT_LIMIT)
            replied = _text_of(getattr(message, "reply_to_message", None))
            if replied:
                question = f"{question}\n(Reply qilingan xabar: {replied[:600]})"
            pulse = await self.pulse_fn(self.store) if self.pulse_fn else ""
            facts, allowed = await self._facts(message, question)
            facts = "\n\n".join(b for b in (facts, await self._attendance(message, question)) if b)
            answer = await self.brain.answer(
                question,
                context,
                asker=_display_name(message.from_user),
                team_pulse=pulse,
                facts=facts,
            )
            if allowed is not None:
                answer, removed = hamroh_facts.enforce_known_handles(
                    answer, allowed | {str(getattr(me, "username", "") or "").lower()}
                )
                if removed:
                    logger.warning("[HAMROH] Toʻqilgan username olib tashlandi: %s", ", ".join(removed))
        else:
            answer = EMPTY_MENTION_REPLY
        await reply_formatted(message, answer)
        if self._is_finance(message):
            return answer
        await self.store.save_message(
            chat_id=message.chat.id, text=answer, user_name="Hamroh", role=ROLE_HAMROH
        )
        return answer


async def _negotiation_handled(message: Any, group_id: Optional[int]) -> bool:
    from src.handlers.team_negotiation_reply import try_handle_reply
    from src.schedulers.team_negotiation_scheduler import get_negotiator, is_enabled

    bot = getattr(message, "bot", None)
    if not is_enabled() or bot is None:
        return False
    try:
        negotiator = get_negotiator(bot)
    except Exception:
        logger.error("[NEGOTIATION] Negotiator yaratilmadi.", exc_info=True)
        return False
    return await try_handle_reply(message, negotiator, group_id)


async def _admit_failure(message: Any) -> None:
    """Savol javobsiz qolmasin: xafa GIF bilan bitta qator. GIF chegarasi toʻlgan boʻlsa jim qoladi."""
    from src.services.core.oisha_mood import SAD, send_with_mood

    try:
        await send_with_mood(
            SAD, message.chat.id, FAILURE_REPLY, reply_to=message.message_id,
            thread_id=message.message_thread_id if getattr(message, "is_topic_message", False) else None,
        )
    except Exception:
        logger.warning("[HAMROH] Xato haqida xabar ketmadi.")


def register_jamoa_hamroh_handlers(
    dispatcher: Any,
    *,
    config_loader: Callable[[], JamoaConfig] = load_config,
    store: Optional[JamoaStore] = None,
    brain: Optional[HamrohBrain] = None,
    get_amocrm_client: Optional[Callable[[], Any]] = None,
) -> Optional[HamrohService]:
    """Legacy catch-all (``AiogramTelethonCompatClient.attach``) dan OLDIN chaqirilishi kerak."""
    cfg = config_loader()
    if not cfg.hamroh_active or getattr(dispatcher, "message", None) is None:
        logger.info("[HAMROH] O'chiq (JAMOA_GROUP_ID yo'q yoki JAMOA_HAMROH_ENABLED=0).")
        return None
    service = HamrohService(
        cfg,
        store or JamoaStore(),
        brain or HamrohBrain(),
        pulse_fn=collect_team_pulse,
        extra_group_ids=internal_group_ids(),
        finance_id=finance_group_id(),
        facts_fn=hamroh_facts.collect_facts,
        amocrm_getter=get_amocrm_client,
        attendance_fn=group_answer.block,
    )

    async def _observer(handler: Any, event: Any, data: dict) -> Any:
        await service.observe(event)
        if await _negotiation_handled(event, cfg.group_id):
            return None  # muddat kelishuviga javob: Hamroh va boshqalar javob bermaydi
        return await handler(event, data)

    async def _addressed(message: Any) -> bool:
        try:
            return await service.is_for_me(message)
        except Exception:
            logger.error("[HAMROH] Murojaatni aniqlashda xato.", exc_info=True)
            return False

    async def _reply(message: Any) -> None:
        try:
            await service.respond(message)
        except Exception:
            logger.error("[HAMROH] Javob berishda xato.", exc_info=True)
            await _admit_failure(message)

    dispatcher.message.outer_middleware.register(_observer)
    dispatcher.message.register(_reply, _addressed)
    logger.info("[HAMROH] Faol: guruh=%s, jami ichki guruhlar=%s", cfg.group_id, len(service.group_ids))
    return service
