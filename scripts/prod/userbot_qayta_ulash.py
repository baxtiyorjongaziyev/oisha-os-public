"""Oisha userbotini qayta ulash — egasi terminalda kod kiritadi.

Faqat Hetzner prod serverda, ``/home/deploy/oisha-os`` papkasidan ishga
tushiriladi::

    cd /home/deploy/oisha-os
    sudo -u deploy ./venv/bin/python scripts/prod/userbot_qayta_ulash.py

Skript nima qiladi:

1. ``.env`` dan ``API_ID``, ``API_HASH`` va ``TELEGRAM_PHONE`` ni oʻqiydi.
2. Telegramʼdan login kodi soʻraydi va uni terminalda kutadi.
3. 2 bosqichli parol (2FA) yoqilgan boʻlsa, parolni yashirin soʻraydi.
4. Yangi session stringni userbot oʻqiydigan uchala joyga yozadi:
   Turso DB (birinchi oʻqiladi), ``data/userbot_session_string.txt`` va
   ``.env`` (``USERBOT_SESSION_STRING``). Eski
   ``auth_userbot_on_oracle.py`` DBʼni yangilamasdi, shuning uchun servis
   eski (oʻlik) DB sessionini olishda davom etardi.

Session string, kod va parol ekranga ham, logga ham chiqarilmaydi.
Kod faqat terminalga kiritiladi: Telegram chatiga yuborilgan kodni Telegram
oʻzi bekor qiladi.
"""

from __future__ import annotations

import asyncio
import getpass
import os
import stat
import sys
from pathlib import Path
from typing import Any, Callable, Optional

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

SESSION_FILE = Path("data") / "userbot_session_string.txt"
ENV_FILE = Path(".env")
ENV_KEY = "USERBOT_SESSION_STRING"
MAX_CODE_TRIES = 3


def replace_env_value(text: str, key: str, value: str) -> str:
    """``.env`` matnida bitta kalitni almashtiradi (yoʻq boʻlsa qoʻshadi).

    Boshqa qatorlar, izohlar va tartib oʻzgarmaydi.
    """
    lines = text.splitlines()
    out: list[str] = []
    replaced = False
    for line in lines:
        stripped = line.lstrip()
        if stripped.startswith("export "):
            stripped = stripped[len("export "):].lstrip()
        if not replaced and stripped.startswith(f"{key}="):
            out.append(f"{key}={value}")
            replaced = True
        elif replaced and stripped.startswith(f"{key}="):
            # Takroriy eski qator qolmasin — aks holda dotenv oxirgisini oladi.
            continue
        else:
            out.append(line)
    if not replaced:
        out.append(f"{key}={value}")
    return "\n".join(out) + "\n"


def write_private(path: Path, text: str) -> None:
    """Faylni faqat egasi oʻqiy oladigan (600) qilib yozadi."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        from src.services.core.windows_private_file import write_private_windows

        write_private_windows(path, text)
        return
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)


def save_session_everywhere(
    session_string: str,
    *,
    env_path: Path = ENV_FILE,
    session_file: Path = SESSION_FILE,
    db_saver: Optional[Callable[[str], None]] = None,
) -> dict[str, bool]:
    """Yangi sessionni DB, fayl va ``.env`` ga yozadi. Natija: qaysi biri oʻtdi."""
    result = {"db": False, "file": False, "env": False}

    if db_saver is None:
        from src.services.core.telegram.session_store import (
            _db_enabled,
            load_session_string_from_db,
            save_session_string_to_db,
        )

        def db_saver(value: str) -> None:
            if not _db_enabled():
                # DB oʻchiq — servis ham DBʼdan oʻqimaydi, fayl yetarli.
                return
            save_session_string_to_db(value)
            if load_session_string_from_db() != value:
                raise RuntimeError("DBʼdagi qiymat yangilanmadi")

    try:
        db_saver(session_string)
        result["db"] = True
    except Exception as exc:  # noqa: BLE001 - egasiga oddiy xabar beramiz
        print(f"⚠️  DBʼga yozib boʻlmadi ({type(exc).__name__}).")

    try:
        write_private(session_file, session_string)
        result["file"] = True
    except OSError as exc:
        print(f"⚠️  {session_file} faylga yozib boʻlmadi ({type(exc).__name__}).")

    try:
        current = env_path.read_text(encoding="utf-8") if env_path.exists() else ""
        write_private(env_path, replace_env_value(current, ENV_KEY, session_string))
        result["env"] = True
    except OSError as exc:
        print(f"⚠️  .env faylga yozib boʻlmadi ({type(exc).__name__}).")

    return result


async def login(
    client: Any,
    phone: str,
    *,
    ask_code: Callable[[str], str] = input,
    ask_password: Callable[[str], str] = getpass.getpass,
) -> bool:
    """Kod (va kerak boʻlsa 2FA parol) bilan kiradi. Muvaffaqiyatda True."""
    from telethon.errors import (
        PhoneCodeExpiredError,
        PhoneCodeInvalidError,
        SessionPasswordNeededError,
    )

    sent = await client.send_code_request(phone)
    print("📩 Telegram ilovangizga (yoki SMS) login kodi yuborildi.")

    for attempt in range(1, MAX_CODE_TRIES + 1):
        code = (
            await asyncio.to_thread(ask_code, "Kodni shu yerga yozing va Enter bosing: ")
        ).strip().replace(" ", "")
        if not code:
            print("Kod boʻsh. Qaytadan yozing.")
            continue
        try:
            await client.sign_in(phone=phone, code=code, phone_code_hash=sent.phone_code_hash)
            return True
        except SessionPasswordNeededError:
            for _ in range(MAX_CODE_TRIES):
                password = await asyncio.to_thread(
                    ask_password,
                    "Telegram 2 bosqichli parolingizni yozing (ekranda koʻrinmaydi): ",
                )
                try:
                    await client.sign_in(password=password)
                    return True
                except Exception as exc:  # noqa: BLE001
                    if type(exc).__name__ == "PasswordHashInvalidError":
                        print("❌ Parol notoʻgʻri. Qaytadan urinib koʻring.")
                        continue
                    raise
            print("❌ Parol 3 marta notoʻgʻri kiritildi. Skriptni qaytadan ishga tushiring.")
            return False
        except PhoneCodeInvalidError:
            left = MAX_CODE_TRIES - attempt
            print(f"❌ Kod notoʻgʻri. Yana {left} ta urinish qoldi." if left else "❌ Kod notoʻgʻri.")
        except PhoneCodeExpiredError:
            print("⌛ Kodning muddati tugadi. Skriptni qaytadan ishga tushiring.")
            return False
    return False


async def main() -> int:
    from dotenv import load_dotenv

    if not sys.stdin.isatty():
        print("Bu skript faqat terminalda, qoʻlda ishga tushiriladi (kod kiritish kerak).")
        return 2
    if not ENV_FILE.exists():
        print("❌ .env topilmadi. Avval: cd /home/deploy/oisha-os")
        return 2

    load_dotenv(ENV_FILE, override=True)
    api_id = os.getenv("API_ID", "").strip()
    api_hash = os.getenv("API_HASH", "").strip()
    phone = os.getenv("TELEGRAM_PHONE", "").strip()
    if not api_id or not api_hash:
        print("❌ .env da API_ID yoki API_HASH yoʻq.")
        return 1
    if not phone:
        phone = (
            await asyncio.to_thread(input, "Userbot telefon raqami (+998... koʻrinishida): ")
        ).strip()
    masked = phone[:5] + "****" + phone[-2:] if len(phone) > 7 else phone

    from telethon import TelegramClient
    from telethon.sessions import StringSession

    print(f"🔌 Telegramʼga ulanmoqda ({masked})...")
    client = TelegramClient(
        StringSession(),
        int(api_id),
        api_hash,
        device_model="Oisha Enterprise v2",
        system_version="Linux Server",
    )
    try:
        await client.connect()
        if not await login(client, phone):
            return 1
        if not await client.is_user_authorized():
            print("❌ Telegram kirishni tasdiqlamadi.")
            return 1
        me = await client.get_me()
        session_string = client.session.save()
    finally:
        await client.disconnect()

    saved = save_session_everywhere(session_string)
    name = getattr(me, "username", None) or getattr(me, "first_name", "") or "?"
    print(f"✅ Kirildi: @{name}")
    print(
        "   Saqlandi — DB: {db}, fayl: {file}, .env: {env}".format(
            **{k: "ha" if v else "YOʻQ" for k, v in saved.items()}
        )
    )
    if not saved["db"]:
        # Servis avval DBʼni oʻqiydi: u yerda eski session qolsa ulanmaydi.
        print("❌ DB yangilanmadi, servis eski sessionni olishi mumkin. Claudeʼga shu xabarni yuboring.")
        return 1
    print("\nKeyingi qadam: sudo systemctl restart oisha")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
