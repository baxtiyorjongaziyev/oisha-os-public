"""Private Telegram commands for the JonBranding delegation protocol."""
import asyncio
import html
import logging
import re
from contextlib import closing, suppress
from datetime import timedelta

from aiogram.exceptions import TelegramBadRequest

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


def command(actor, request, cmd, args, admin):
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
        return d.process(actor, request, new=(uid, team[uid]["name"], *fields[1:]))
    if cmd == "nazorat":
        if args and not valid_id(args):
            raise ValueError("/nazorat 1")
        return d.process(actor, request, page=int(args or 1)-1)
    parts = args.split(maxsplit=2)
    if not parts or not valid_id(parts[0]):
        raise ValueError("/v ID amal izoh")
    num, action, note = (parts + ["", ""])[:3]
    return d.process(actor, request, job=int(num), action=action, note=note)


def valid_id(value):
    return value.isdecimal() and len(value) <= 10 and int(value) > 0


def is_accepted(args):
    """«/v ID qabul ...» — rahbar ishni qabul qildi."""
    return args.split(maxsplit=2)[1:2] == ["qabul"]


async def notify(bot, uid, body, admin, options=None, mood=None):
    options = options or OPTIONS
    try:
        if admin(uid) or uid in await asyncio.to_thread(roster):
            if mood and await send_with_mood(mood, uid, body, parse_mode=options.get("parse_mode")):
                return True
            try:
                await bot.send_message(uid, body, **options)
            except TelegramBadRequest:
                if options.get("parse_mode") != "HTML":
                    raise
                # HTML rad etilsa, xabar yoʻqolmasin: oddiy matn qilib yuboramiz.
                plain = html.unescape(re.sub(r"<[^>]+>", "", body))
                await bot.send_message(uid, plain, **OPTIONS)
            return True
    except Exception as exc:
        LOG.warning("Delegation notification failed: %s", type(exc).__name__)
    return False


def alerts():
    """Har bir odamga bitta jamlangan eslatma: [([uid], matn), ...]."""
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
    return [([uid], dg.digest(uid, entries, when)) for uid, entries in people.items()]


async def monitor(bot, admin, stopping: asyncio.Event):
    while not stopping.is_set():
        try:
            for targets, body in await asyncio.to_thread(alerts):
                for uid in targets:
                    await notify(bot, uid, body, admin, options=DIGEST_OPTIONS, mood=WAITING)
                    await asyncio.sleep(1)
        except Exception:
            LOG.exception("Delegation reminder check failed")
        with suppress(TimeoutError):
            await asyncio.wait_for(stopping.wait(), timeout=600)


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
        try:
            peer, body = await asyncio.to_thread(
                run_command, uid, f"{uid}:{message.message_id}", command.command,
                args, admin)
            mood = GLAD if peer and command.command == "v" and is_accepted(args) else None
            if peer and not await notify(message.bot, peer, body, admin, options=DIGEST_OPTIONS, mood=mood):
                body += "\n⚠️ Saqlandi. Ikkinchi tomonga yetkazish tasdiqlanmadi."
        except ValueError as exc:
            body = html.escape(str(exc), quote=False)
        if mood and await send_with_mood(mood, uid, body, event=False):
            return
        try:
            await message.answer(body, **DIGEST_OPTIONS)
        except TelegramBadRequest:
            await message.answer(html.unescape(re.sub(r"<[^>]+>", "", body)), **OPTIONS)

    run_command = command
    dp.message.register(handle, F.chat.type == "private", Command("vazifa", "v", "nazorat"))
    dp.startup.register(start)
    dp.shutdown.register(stop)
