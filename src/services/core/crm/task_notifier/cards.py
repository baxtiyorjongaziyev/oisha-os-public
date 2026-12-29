"""Priority cards from the authenticated CRM poll. Keep each destination independent."""
from __future__ import annotations

import asyncio
import html
import logging
import re
from collections import Counter
from datetime import datetime

from src.services.core.crm.staff_address import address_name_of
from src.services.core.crm.stage_sla import SALES_GROUP_ID
from src.services.core.crm.task_notifier import digest, reply_followup
from src.services.core.crm.task_notifier.formatter import (
    DEFAULT_SUBDOMAIN,
    _crm_buttons,
)
from src.services.core.crm.task_notifier.priority import Card, ranked_cards
from src.services.core.crm.team_roster import get_active_staff
from src.services.core.daily_priority.gatherer import MAX_PER_MEMBER
from src.time_utils import get_local_timezone

logger = logging.getLogger("AmoCRMTaskNotifier")
PREFIX = "seller_task_card"
# Keep long contact and bank numbers inside the CRM.
_PRIVATE_NUMBER = re.compile(r"(?<!\d)\+?(?:\d[ ()-]*){9,19}(?!\d)")


def _safe(value, limit):
    masked = _PRIVATE_NUMBER.sub("… ", str(value))
    return html.escape(digest._truncate(masked, limit), quote=False)


def render(card: Card, subdomain: str, now: datetime) -> tuple[str, list]:
    title = str(card.lead.get("name") or "").strip(" |") or f"Bitim #{card.ids[1]}"
    if re.match(r"^(?:call (?:to|from)|пропущенный звонок|звонок)\b", title, re.IGNORECASE):
        title = f"Bitim #{card.ids[1]}"
    elif "(" in title and _PRIVATE_NUMBER.fullmatch(title.rsplit("(", 1)[1]):
        title = title.rsplit("(", 1)[0].strip() or f"Bitim #{card.ids[1]}"
    due = datetime.fromtimestamp(float(card.task["complete_till"]), tz=get_local_timezone())
    timing = "Muddat oʻtgan" if due < now else "Muddat"
    name = address_name_of(card.member)
    action = re.sub(r"(?i)\s*(?:Natijani va keyingi aloqa|Oxirgi kelishuv, javob yetkazilgani).*", "", card.action)
    action = _safe(action, 850)
    if due < now:
        action = f"<i>CRMdagi avvalgi vazifa</i>\n{action}"
    hint = digest._task_hint(card.task, card.lead)
    if hint:
        action += "\n" + hint.removeprefix(" · ")
    text = (
        f"<b>{_safe(title, 100)}</b>\n"
        f"{_safe(name, 40)} · {timing} {due:%d.%m.%Y %H:%M}\n\n"
        f"<b>{card.reason}</b>\n{action}\n\n"
        "Avval oxirgi kelishuvni tekshiring. Natija va keyingi aloqa vaqtini CRMga yozing. "
        "Bajarilmasa, sababini yozing."
    )
    if not isinstance(subdomain, str) or not re.fullmatch(r"[a-zA-Z0-9-]+", subdomain):
        subdomain = DEFAULT_SUBDOMAIN
    return text, _crm_buttons("leads", card.ids[1], subdomain)


def active_sellers() -> dict:
    staff = get_active_staff(include_owner=False, roles=("seller",))
    ids = Counter(m.tg_user_id for m in staff)
    return {m.slug: m for m in staff if m.active and m.role == "seller" and m.tg_user_id
            and m.tg_user_id > 0 and ids[m.tg_user_id] == 1 and digest.SELLER_TOPICS.get(m.slug, 0) > 0}


def _routes(card):
    yield "dm", card.member.tg_user_id, None
    yield "topic", SALES_GROUP_ID, digest.SELLER_TOPICS[card.member.slug]


async def claim_card_reply(db, amo, item: dict, now: datetime) -> tuple[str, str] | None:
    """Recheck the current CRM assignment and share one reply claim across both copies."""
    task = await amo.get_task(item["task_id"])
    if not task or task.get("complete_till") != item["card_due"]:
        return None
    members = await asyncio.to_thread(active_sellers)
    current = await ranked_cards(amo, [task], now, members)
    if not current or current[0].ids != [item["task_id"], item["lead_id"]]:
        return None
    card = current[0]
    if card.member.tg_user_id != item["card_owner"]:
        return None
    claim = _receipt(card, "reply")
    return claim if await db.claim_job_run(*claim) else None


async def release_unchanged_reply(db, amo, item: dict, claim: tuple[str, str]) -> None:
    """Ambiguous or changed CRM results keep the claim. A verified no-op can retry."""
    task = await amo.get_task(item["task_id"])
    if (task and task.get("id") == item["task_id"] and not task.get("is_completed")
            and task.get("complete_till") == item["card_due"]
            and digest._entity(task) == ("leads", item["lead_id"])):
        await db.release_job_run(*claim)


def _receipt(card: Card, channel: str) -> tuple[str, str]:
    # Stable across restarts and following days. A rescheduled deadline is a new action.
    due = datetime.fromtimestamp(float(card.task["complete_till"]), tz=get_local_timezone())
    key = f"{PREFIX}:{card.member.slug}:{card.ids[0]}:{channel}:{due:%H%M%S}"
    return key, due.date().isoformat()


async def select_cards(db, ranked: list[Card], now: datetime) -> list[Card]:
    """Fill vacant daily slots only. Revalidate the seller and task on every retry."""
    key = f"{PREFIX}:plan:{now:%Y-%m-%d}"
    plan = await db.get_state(key, {})
    selected = []
    for card in ranked:
        slots = plan.setdefault(card.member.slug, [])
        if card.ids not in slots:
            if len(slots) >= MAX_PER_MEMBER or any(lid == card.ids[1] for _, lid in slots):
                continue
            if await db.is_job_run(*_receipt(card, "dm")) and await db.is_job_run(*_receipt(card, "topic")):
                continue
            slots.append(card.ids)
        selected.append(card)
    if selected:
        await db.set_state(key, plan)
    return selected


async def _send(bot, db, card, route, text, buttons):
    channel, chat, thread = route
    claim = _receipt(card, channel)
    if not await db.claim_job_run(*claim):
        return False
    try:
        sent = await bot.send_message(
            chat_id=chat, message_thread_id=thread, text=text, buttons=buttons,
            parse_mode="HTML", disable_web_page_preview=True,
        )
    except Exception as exc:
        # Ambiguous transport failures may have reached Telegram. Never replay blindly.
        if not isinstance(exc, (TimeoutError, ConnectionError)) and type(exc).__name__ not in {
            "TelegramNetworkError", "TelegramServerError"
        }:
            await db.release_job_run(*claim)
        raise
    mid = int(getattr(sent, "message_id", 0) or 0)
    if not mid:
        logger.warning("[TASK_CARD] %s unconfirmed, keeping claim", channel)
        return False
    items = reply_followup.digest_items([(card.task, card.lead)])
    items[0].update(card_owner=card.member.tg_user_id, card_due=int(card.task["complete_till"]))
    await reply_followup.remember_digest(db, chat, mid, card.member.slug, items)
    logger.info("[TASK_CARD] delivered task=%s route=%s message=%s", card.ids[0], channel, mid)
    return True


async def deliver_cards(bot, db, selected: list[Card], subdomain: str, now: datetime, stats: dict):
    sent_to = set()
    for card in selected:
        text, buttons = render(card, subdomain, now)
        for route in _routes(card):
            channel, chat, _ = route
            try:
                if chat in sent_to and not await db.is_job_run(*_receipt(card, channel)):
                    await asyncio.sleep(1.1)
                if await _send(bot, db, card, route, text, buttons):
                    sent_to.add(chat)
                    key = f"card_{channel}_sent"
                    stats[key] = stats.get(key, 0) + 1
            except Exception as exc:  # noqa: BLE001 - isolate each destination and avoid logging message content
                logger.warning("[TASK_CARD] %s unavailable: %s", channel, type(exc).__name__)


async def poll_cards(amo, bot, db, now: datetime, stats: dict) -> list | None:
    """One selection per 15-minute slot across both scheduler instances."""
    if not bot or not db or not hasattr(db, "claim_job_run"):
        return None
    tasks = None
    try:
        tick = f"{PREFIX}:poll:{now.hour}:{now.minute // 15}"
        if not await db.claim_job_run(tick, now.date().isoformat()):
            return None
        tasks = await amo.get_tasks(is_completed=False)
        members = await asyncio.to_thread(active_sellers)
        ranked = await ranked_cards(amo, tasks, now, members)
        selected = await select_cards(db, ranked, now)
        await deliver_cards(bot, db, selected, getattr(amo, "subdomain", None), now, stats)
    except Exception as exc:  # noqa: BLE001 - the independent daily report must still run
        logger.warning("[TASK_CARD] selection unavailable: %s", type(exc).__name__)
    return tasks
