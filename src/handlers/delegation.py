"""Private Telegram commands for the JonBranding delegation protocol."""
import asyncio
import html
import logging
import re
from contextlib import closing, suppress
from datetime import datetime, timedelta
from typing import NamedTuple

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from src.services.core import delegation as d
from src.services.core import delegation_digest as dg
from src.services.core.crm.team_roster import get_active_staff
from src.services.core.oisha_mood import GLAD, WAITING, send_with_mood

LOG = logging.getLogger(__name__)
HELP = """Rahbar /vazifa kalit | YYYY-MM-DD HH:MM | natija | qabul mezoni
/nazorat — ochiq ishlar, /v ID — karta
Ijrochi /v ID ol → tushundim [reja] → roziman → boshladim [qadam] → topshirdim [dalil]
/v ID savol [savol yoki taklif]
/v ID tosiq [sabab va kerakli yordam]
Rahbar /v ID izoh [javob], muddat [yangi sana va vaqt], qaytar [kamchilik] yoki qabul [tekshiruv xulosasi]
Har bir amalni alohida /v ID bilan yozing."""
OPTIONS = {"parse_mode": None, "disable_web_page_preview": True}
DIGEST_OPTIONS = {"parse_mode": "HTML", "disable_web_page_preview": True}


def roster():
    return {int(m.tg_user_id): {"key": m.slug, "name": m.name}
            for m in get_active_staff(include_owner=False) if m.tg_user_id and int(m.tg_user_id) > 0}


def command(actor, request, cmd, args, admin, receipt_ids=None):
    team = roster()
    if not admin(actor) and actor not in team:
        return None, "Faqat jamoa uchun."
    if len(args) > 400:
        raise ValueError("400 belgigacha yozing.")
    if cmd == "vazifa":
        if not admin(actor):
            return None, html.escape(HELP, quote=False)
        if not args:
            names = "\n".join(f"{m['key']} — {m['name']}" for m in team.values())
            body = HELP + "\n" + (names or "Telegram ID biriktirilgan xodim topilmadi.")
            return None, html.escape(body, quote=False)
        fields = [s.strip() for s in args.split("|")]
        ids = [uid for uid, m in team.items() if m["key"] == fields[0]]
        if len(fields) != 4 or len(ids) != 1:
            raise ValueError("Kalit va maydonlarni tekshiring. /vazifa")
        uid = ids[0]
        return d.process(actor, request, new=(uid, team[uid]["name"], *fields[1:]), receipt_ids=receipt_ids)
    if cmd == "nazorat":
        if args and not valid_id(args):
            raise ValueError("/nazorat 1")
        return d.process(actor, request, page=int(args or 1)-1, receipt_ids=receipt_ids)
    parts = args.split(maxsplit=2)
    if not parts or not valid_id(parts[0]):
        raise ValueError("/v ID amal izoh")
    num, action, note = (parts + ["", ""])[:3]
    return d.process(actor, request, job=int(num), action=action, note=note, receipt_ids=receipt_ids)


def valid_id(value):
    return value.isdecimal() and len(value) <= 10 and int(value) > 0


def is_accepted(args):
    """«/v ID qabul ...» — rahbar ishni qabul qildi."""
    return args.split(maxsplit=2)[1:2] == ["qabul"]


def receipt_options(jobs, options=None):
    options = options or DIGEST_OPTIONS
    if not jobs:
        return options
    buttons = [InlineKeyboardButton(text=f"№{job} · Oldim", callback_data=f"job:ol:{job}") for job in jobs]
    markup = InlineKeyboardMarkup(inline_keyboard=[buttons[i:i+2] for i in range(0, len(buttons), 2)])
    return {**options, "reply_markup": markup}


async def notify(bot, uid, body, admin, options=None, mood=None):
    options = options or OPTIONS
    try:
        if admin(uid) or uid in await asyncio.to_thread(roster):
            if mood and "reply_markup" not in options and await send_with_mood(
                mood, uid, body, parse_mode=options.get("parse_mode")
            ):
                return True
            try:
                await bot.send_message(uid, body, **options)
            except TelegramBadRequest:
                if options.get("parse_mode") != "HTML":
                    raise
                # HTML rad etilsa, xabar yoʻqolmasin: oddiy matn qilib yuboramiz.
                plain = html.unescape(re.sub(r"<[^>]+>", "", body))
                await bot.send_message(uid, plain, **{**options, **OPTIONS})
            return True
    except Exception as exc:
        LOG.warning("Delegation notification failed: %s", type(exc).__name__)
    return False


class Reminder(NamedTuple):
    uid: int
    entries: list
    when: datetime

    def receipts(self):
        return [r["id"] for r, _ in self.entries[:dg.MAX_ITEMS] if r["worker"] == self.uid and r["state"] == "yangi"]

    def text(self):
        failed = d.unconfirmed(self.uid) if any(r["boss"] == self.uid for r, _ in self.entries) else ()
        return dg.digest(self.uid, self.entries, self.when, failed)


def alerts():
    """Reserve one attempt per day. Worker deliveries precede their supervisor digest."""
    when = d.now()
    if not d.DB.exists() or not 9 <= when.hour < 19 or when.weekday() == 6:
        return []
    today = when.strftime("%Y-%m-%d")
    stamp = when.strftime(d.FMT)
    cutoff = (when - timedelta(hours=2)).strftime(d.FMT)
    people = {}
    with closing(d.connect()) as db, db:
        rows = db.execute("""SELECT * FROM jobs WHERE state != 'yopildi'
            AND (reminded IS NULL OR reminded < ?) AND
            (due <= ? OR (changed <= ? AND state != 'ishda')) ORDER BY due, id LIMIT 100""",
                          (today, stamp, cutoff))
        for r in rows.fetchall():
            db.execute("UPDATE jobs SET reminded=? WHERE id=?", (today, r["id"]))
            if dg.is_test(r):
                continue
            last = db.execute("SELECT note FROM history WHERE job=? ORDER BY rowid DESC LIMIT 1",
                              (r["id"],)).fetchone()
            note = last["note"] if last and last["note"] != r["due"] else ""
            targets = [r["boss"]]
            if r["state"] not in {"tekshiruvda", "savol", "toʻsiq"}:
                targets.append(r["worker"])
            for uid in dict.fromkeys(targets):
                people.setdefault(uid, []).append((r, note))
        batches = [Reminder(uid, entries, when) for uid, entries in people.items()]
        for batch in batches:
            if jobs := batch.receipts():
                d.write_delivery(db, batch.uid, jobs, stamp, sent=False)
    return sorted(batches, key=lambda batch: not batch.receipts())


async def send_card(bot, uid, body, admin, jobs, mood=None):
    sent = await notify(bot, uid, body, admin, options=receipt_options(jobs), mood=mood)
    await _record_delivery(uid, jobs, sent)
    return sent


async def _record_delivery(uid, jobs, sent):
    if jobs:
        try:
            await asyncio.to_thread(d.record_delivery, uid, jobs, sent)
        except Exception:
            LOG.exception("Could not record delegation delivery")


async def monitor(bot, admin, stopping: asyncio.Event):
    while not stopping.is_set():
        try:
            for batch in await asyncio.to_thread(alerts):
                body = await asyncio.to_thread(batch.text)
                await send_card(bot, batch.uid, body, admin, batch.receipts(), WAITING)
                await asyncio.sleep(1)
        except Exception:
            LOG.exception("Delegation reminder check failed")
        with suppress(TimeoutError):
            await asyncio.wait_for(stopping.wait(), timeout=600)


async def acknowledge(query, admin):
    message, actor = query.message, query.from_user
    if (not message or actor.is_bot or message.chat.type != "private"
            or message.chat.id != actor.id or not valid_id(query.data.removeprefix("job:ol:"))):
        await query.answer("Bu tugma faqat oʻz vazifangiz uchun.")
        return
    job = int(query.data.removeprefix("job:ol:"))
    try:
        peer, body = await asyncio.to_thread(
            command, actor.id, f"button:{actor.id}:{query.id}", "v", f"{job} ol", admin)
    except ValueError:
        await query.answer("Vazifa holatini /nazorat orqali tekshiring.")
        return
    if not peer:
        await query.answer(body)
        return
    with suppress(TelegramBadRequest):
        await query.answer("Vazifani olganingiz qayd etildi.")
    if not await notify(message.bot, peer, body, admin, options=DIGEST_OPTIONS):
        body += "\n⚠️ Saqlandi. Rahbarga yetkazish tasdiqlanmadi."
    await message.answer(body, **DIGEST_OPTIONS)


def register(dp, admin):
    from aiogram import F
    from aiogram.filters import Command

    task = None
    stopping = None

    async def start(bot):
        nonlocal task, stopping
        if task is None or task.done():
            stopping = asyncio.Event()
            task = asyncio.create_task(monitor(bot, admin, stopping), name="delegation_reminders")

    async def stop():
        # alerts() already claimed the batch. Wake idle monitors and let the
        # normal handler drain finish active deliveries with the session open.
        if stopping is not None:
            stopping.set()

    async def handle(message, command):
        uid = message.from_user.id
        if message.chat.id != uid or message.from_user.is_bot:
            return
        args, mood = (command.args or "").strip(), None
        jobs = []
        try:
            peer, body = await asyncio.to_thread(
                run_command, uid, f"{uid}:{message.message_id}", command.command,
                args, admin, jobs)
            mood = GLAD if peer and command.command == "v" and is_accepted(args) else None
            if peer:
                if not await send_card(message.bot, peer, body, admin, jobs, mood):
                    body += "\n⚠️ Saqlandi. Ikkinchi tomonga yetkazish tasdiqlanmadi."
                jobs = []
        except ValueError as exc:
            body = html.escape(str(exc), quote=False)
        if mood and await send_with_mood(mood, uid, body, event=False):
            return
        try:
            await message.answer(body, **receipt_options(jobs))
        except TelegramBadRequest:
            await message.answer(html.unescape(re.sub(r"<[^>]+>", "", body)), **receipt_options(jobs, OPTIONS))
        await _record_delivery(uid, jobs, True)

    async def receive(query):
        await acknowledge(query, admin)

    run_command = command
    dp.callback_query.register(receive, F.data.startswith("job:ol:"))
    dp.message.register(handle, F.chat.type == "private", Command("vazifa", "v", "nazorat"))
    dp.startup.register(start)
    dp.shutdown.register(stop)
