"""Qurbon Hayit tabrigi — Tez natija 2/3/4/5 guruh a'zolariga."""
import asyncio
import contextlib
import os
import random
import sys
import urllib.parse
import urllib.request

from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.errors import (
    ChatAdminRequiredError,
    FloodWaitError,
    InputUserDeactivatedError,
    PeerIdInvalidError,
    UserNotMutualContactError,
    UsernameInvalidError,
    UsernameNotOccupiedError,
)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from scripts.telethon_guard import (  # noqa: E402
    SessionConflictError,
    SessionMissingError,
    guarded_connect,
    guarded_is_authorized,
    prepare,
    single_flight,
)

API_ID = int(os.environ["API_ID"])
API_HASH = os.environ["API_HASH"]
BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
OWNER_ID = int(os.environ.get("OWNER_ID", "100000001"))

# Session tanlash va xavfsizlik tekshiruvi telethon_guard da — prod userbot
# kaliti hech qachon Oracle VM dan tashqarida ochilmasligi kerak.
DEDICATED_SESSION_ENV = "QURBON_SESSION_STRING"

import re
from src.private_identity import real_text

TARGET_GROUPS = [
    "Tez natija 2", "Tez natija 3", "Tez natija 4", "Tez natija 5", "Tez natija 6",
    '"TEZ NATIJA 2" UMUMIY', '"TEZ NATIJA 3" UMUMIY', '"TEZ NATIJA 4" UMUMIY', '"TEZ NATIJA 5" UMUMIY', '"TEZ NATIJA 6" UMUMIY',
    "TN2 Gr", "TN3 Gr", "TN4 Gr", "TN5 Gr", "TN6 Gr",
]
TARGET_GROUP_IDS = [
    int(os.environ.get("TN6_GROUP_ID", real_text("-1009000001003"))),
    int(os.environ.get("TN5_GROUP_ID", real_text("-1009000001004"))),
    int(os.environ.get("TN4_GROUP_ID", real_text("-1009000001005"))),
    int(os.environ.get("TN3_GROUP_ID", real_text("-1009000001006"))),
    int(os.environ.get("TN2_GROUP_ID", real_text("-1009000001007"))),
]


def extract_first_name(raw_name: str) -> str:
    cleaned = re.sub(r'\bTN[0-9]*\s*Gr\b', '', raw_name, flags=re.IGNORECASE)
    cleaned = re.sub(r'\bTN[0-9]+\b', '', cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r'\|.*', '', cleaned)  # "Xurshidbek | PCG TN4" -> "Xurshidbek"
    cleaned = cleaned.strip()
    parts = cleaned.split()
    return parts[0].capitalize() if parts else "Do'st"


def build_message(first_name: str) -> str:
    return (
        f"Assalomu alaykum, {first_name}!\n\n"
        "Qurbon hayit muborak bo'lsin 🌙\n"
        "Alloh taolo qurboningizni qabul qilsin,\n"
        "oilangizga baraka va sog'lik bersin!\n\n"
        "Hayit tantanali o'tsin 🤲"
    )


def send_tg_notification(text: str) -> None:
    if not BOT_TOKEN:
        return
    try:
        url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
        data = urllib.parse.urlencode({"chat_id": OWNER_ID, "text": text}).encode()
        with urllib.request.urlopen(url, data=data, timeout=10):
            pass
    except Exception as e:
        print(f"Notification failed: {e}")


async def collect_members(client: TelegramClient) -> list[dict]:
    seen_ids: set[int] = set()
    members: list[dict] = []
    found_groups: list[str] = []
    found_dialog_ids: set[int] = set()
    all_dialogs = [d async for d in client.iter_dialogs()]

    for dialog in all_dialogs:
        title = (dialog.title or "").strip()
        is_name_match = any(title.lower() == g.lower() for g in TARGET_GROUPS)
        is_id_match = dialog.id in TARGET_GROUP_IDS
        if not (is_name_match or is_id_match):
            continue
        found_dialog_ids.add(dialog.id)
        found_groups.append(f"{title} ({dialog.id})")
        print(f"Guruh topildi: {title} (ID: {dialog.id})")
        try:
            async for user in client.iter_participants(dialog):
                if user.bot or user.deleted or user.id in seen_ids:
                    continue
                seen_ids.add(user.id)
                members.append({
                    "id": user.id,
                    "first_name": (user.first_name or "").strip() or "Do'st",
                    "username": user.username or "",
                })
        except ChatAdminRequiredError:
            print(f"  SKIP {title}: admin huquqi kerak")
        except Exception as e:
            print(f"  SKIP {title}: {e}")

    missing_ids = [gid for gid in TARGET_GROUP_IDS if gid not in found_dialog_ids]
    if missing_ids:
        msg = f"OGOHLANTIRISH: {len(missing_ids)} guruh topilmadi (ID: {missing_ids})"
        print(msg)
        send_tg_notification(msg)

    return members


async def send_to_member(client: TelegramClient, member: dict) -> None:
    first_name = extract_first_name(member["first_name"])
    message = build_message(first_name)
    await client.send_message(member["id"], message)


async def run() -> None:
    send_tg_notification("⚙️ Workflow ishga tushdi — Telethon ulanmoqda...")
    source = prepare(DEDICATED_SESSION_ENV)
    client = TelegramClient(StringSession(source.string), API_ID, API_HASH)
    try:
        await guarded_connect(client, source)
        if not await guarded_is_authorized(client, source):
            send_tg_notification(
                f"❌ Session muddati tugagan yoki noto'g'ri ({source.origin}). "
                "Yangi session kerak."
            )
            await client.disconnect()
            return
    except SessionConflictError:
        # Xabar main() da yuboriladi — bu yerda faqat ulanishni yopamiz.
        with contextlib.suppress(Exception):
            await client.disconnect()
        raise
    except Exception as e:
        send_tg_notification(f"❌ Telethon ulana olmadi: {e}")
        raise
    print("Telethon ulandi — guruhlar skanerlanmoqda...")
    send_tg_notification("✅ Telethon ulandi — guruhlar skanerlanmoqda...")

    members = await collect_members(client)
    total = len(members)
    print(f"Jami unikal a'zolar: {total}")

    if total == 0:
        send_tg_notification("Qurbon Hayit tabrigi: hech kim topilmadi. Guruh nomlarini tekshiring.")
        await client.disconnect()
        return

    send_tg_notification(
        f"Qurbon Hayit tabrigi boshlandi\n"
        f"{total} kishi ro'yxatda\n"
        f"~{total * 10 // 60} daqiqa ketadi"
    )

    sent = 0
    failed = 0

    try:
        for i, member in enumerate(members):
            label = f"[{i+1}/{total}] id={member['id']}"
            try:
                await send_to_member(client, member)
                sent += 1
                print(f"OK {label}")
            except FloodWaitError as e:
                wait_sec = e.seconds + 5
                print(f"FloodWait {wait_sec}s — {label}")
                await asyncio.sleep(wait_sec)
                try:
                    await send_to_member(client, member)
                    sent += 1
                    print(f"OK (retry) {label}")
                except Exception as retry_err:
                    failed += 1
                    print(f"FAIL (retry) {label}: {retry_err}")
                continue
            except (
                UserNotMutualContactError,
                InputUserDeactivatedError,
                PeerIdInvalidError,
                UsernameNotOccupiedError,
                UsernameInvalidError,
            ) as e:
                failed += 1
                print(f"SKIP {label}: {type(e).__name__}")
            except Exception as e:
                failed += 1
                print(f"FAIL {label}: {e}")

            if (i + 1) % 50 == 0:
                send_tg_notification(
                    f"Jarayon: {i+1}/{total}\n{sent} yuborildi, {failed} xato"
                )

            await asyncio.sleep(random.uniform(8, 12))
    finally:
        await client.disconnect()

    summary = (
        f"Qurbon Hayit tabrigi yakunlandi!\n"
        f"Yuborildi: {sent}\n"
        f"Xato: {failed}\n"
        f"Jami: {total}"
    )
    send_tg_notification(summary)
    print(summary)


async def main() -> None:
    """Bitta hostda faqat bitta userbot skripti ulansin (single-flight)."""
    try:
        with single_flight("userbot_oneoff"):
            await run()
    except (SessionConflictError, SessionMissingError) as exc:
        print(f"TO'XTATILDI: {exc}")
        send_tg_notification(f"⛔️ Qurbon Hayit tabrigi to'xtatildi\n\n{exc}")
        raise


if __name__ == "__main__":
    asyncio.run(main())
