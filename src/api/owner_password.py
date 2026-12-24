"""Egasi uchun email + parol: parolni oʻrnatish, bcrypt xesh va xavfsizlik xabarlari.

Qoidalar:
- parolni faqat Telegram orqali kirgan egasi (``OWNER_ID``) oʻrnatadi yoki almashtiradi;
- har forma bir martalik, 15 daqiqalik token bilan keladi (bazada faqat SHA-256 xeshi);
- egasi uchun faqat bitta email ishlaydi: yangisi qoʻyilsa, eskisining paroli oʻchiriladi;
- parol hech qayerga (log, xabar, baza) ochiq holda yozilmaydi, faqat bcrypt xeshi.
"""
from __future__ import annotations

import hashlib
import logging
import os
import secrets
import time
from typing import Any, Dict, Optional

import bcrypt

from src.api import web_auth_store

logger = logging.getLogger(__name__)

SETUP_PATH = "/api/auth/password/setup"
TOKEN_TTL_SECONDS = 15 * 60
MIN_LENGTH = 12
MAX_LENGTH = 64
_BCRYPT_PREFIX = "bcrypt$"
_BCRYPT_MAX_BYTES = 72
_UNKNOWN = "nomaʼlum"
EMAIL_TAKEN_TEXT = "Bu email boshqa hisobga tegishli. Boshqa email tanlang."


class EmailTakenError(ValueError):
    """Email boshqa (egasi boʻlmagan) hisobga tegishli."""


# --- Xesh -------------------------------------------------------------------

def hash_password(password: str) -> str:
    raw = (password or "").encode("utf-8")
    if not raw or len(raw) > _BCRYPT_MAX_BYTES:
        raise ValueError("parol uzunligi notoʻgʻri")
    return _BCRYPT_PREFIX + bcrypt.hashpw(raw, bcrypt.gensalt(rounds=12)).decode("ascii")


def verify_password(password: str, stored: str) -> bool:
    if not stored.startswith(_BCRYPT_PREFIX):
        return False
    raw = (password or "").encode("utf-8")
    if not raw or len(raw) > _BCRYPT_MAX_BYTES:
        return False
    try:
        return bcrypt.checkpw(raw, stored[len(_BCRYPT_PREFIX):].encode("ascii"))
    except ValueError:
        return False


# --- Bir martalik token -----------------------------------------------------

def _token_conn():
    conn = web_auth_store._conn()
    conn.execute(
        "CREATE TABLE IF NOT EXISTS owner_pw_tokens ("
        " token_hash TEXT PRIMARY KEY, expires_at REAL NOT NULL, used INTEGER NOT NULL DEFAULT 0)"
    )
    return conn


def _digest(token: str) -> str:
    return hashlib.sha256(str(token or "").encode("utf-8")).hexdigest()


def issue_setup_token(now: Optional[float] = None) -> str:
    now = time.time() if now is None else now
    token = secrets.token_urlsafe(32)
    with _token_conn() as c:
        c.execute("DELETE FROM owner_pw_tokens WHERE expires_at < ? OR used = 1", (now,))
        c.execute(
            "INSERT INTO owner_pw_tokens (token_hash, expires_at) VALUES (?, ?)",
            (_digest(token), now + TOKEN_TTL_SECONDS),
        )
        c.commit()
    return token


def setup_token_valid(token: str, now: Optional[float] = None) -> bool:
    if not token:
        return False
    now = time.time() if now is None else now
    with _token_conn() as c:
        row = c.execute(
            "SELECT 1 FROM owner_pw_tokens WHERE token_hash = ? AND used = 0 AND expires_at >= ?",
            (_digest(token), now),
        ).fetchone()
    return row is not None


def consume_setup_token(token: str, now: Optional[float] = None) -> bool:
    """Tokenni bir marta ishlatadi. Muvaffaqiyatda qolgan tokenlar ham oʻchadi."""
    if not token:
        return False
    now = time.time() if now is None else now
    with _token_conn() as c:
        cur = c.execute(
            "UPDATE owner_pw_tokens SET used = 1 WHERE token_hash = ? AND used = 0 AND expires_at >= ?",
            (_digest(token), now),
        )
        ok = cur.rowcount == 1
        if ok:
            c.execute("DELETE FROM owner_pw_tokens WHERE token_hash != ?", (_digest(token),))
        c.commit()
    return ok


# --- Egasi hisobi -----------------------------------------------------------

def validate(email: str, password: str, confirm: str) -> Optional[str]:
    """Xato boʻlsa foydalanuvchiga koʻrsatiladigan matn, aks holda None."""
    clean = (email or "").strip().lower()
    if not clean or len(clean) > 254 or "@" not in clean or " " in clean:
        return "Email manzilini toʻgʻri yozing."
    if len(password or "") < MIN_LENGTH:
        return f"Parol kamida {MIN_LENGTH} belgidan iborat boʻlsin."
    if len(password) > MAX_LENGTH or len(password.encode("utf-8")) > _BCRYPT_MAX_BYTES:
        return f"Parol {MAX_LENGTH} belgidan oshmasin."
    if password != confirm:
        return "Ikkala parol bir xil emas."
    if password.strip().lower() == clean:
        return "Parol email bilan bir xil boʻlmasin."
    return None


def current_owner_email() -> str:
    with web_auth_store._conn() as c:
        row = c.execute(
            "SELECT email FROM web_users WHERE role = 'owner' AND password_hash != '' "
            "ORDER BY id DESC LIMIT 1"
        ).fetchone()
    return str(row["email"]) if row else ""


def set_owner_credentials(email: str, password: str) -> Dict[str, Any]:
    """Egasining yagona email + parolini yozadi. Boshqa xodim emailiga yozmaydi."""
    clean = (email or "").strip().lower()
    pw_hash = hash_password(password)
    with web_auth_store._conn() as c:
        row = c.execute("SELECT id, role FROM web_users WHERE email = ?", (clean,)).fetchone()
        if row and str(row["role"]) != "owner":
            raise EmailTakenError(clean)
        if row:
            c.execute("UPDATE web_users SET password_hash = ? WHERE email = ?", (pw_hash, clean))
        else:
            c.execute(
                "INSERT INTO web_users (email, name, password_hash, role, created_at)"
                " VALUES (?, ?, ?, 'owner', ?)",
                (clean, "Egasi", pw_hash, time.time()),
            )
        # Egasi uchun faqat bitta email: eskilarining paroli oʻchadi.
        c.execute(
            "UPDATE web_users SET password_hash = '' WHERE role = 'owner' AND email != ?",
            (clean,),
        )
        c.commit()
    return {"email": clean, "created": row is None}


# --- Telegram xabarlari ----------------------------------------------------

def mask_email(email: str) -> str:
    name, _, domain = (email or "").partition("@")
    if not domain:
        return "***"
    return f"{name[:1]}***@{domain}"


def _when(ts: Optional[float] = None) -> str:
    t = time.gmtime(int(ts if ts is not None else time.time()) + 5 * 3600)
    return f"{t.tm_mday:02d}.{t.tm_mon:02d}.{t.tm_year}, {t.tm_hour:02d}:{t.tm_min:02d}"


def login_alert_text(email: str, ip: str, agent: str) -> str:
    return (
        "🔐 Oisha paneliga email va parol bilan kirildi\n"
        f"Email: {mask_email(email)}\n"
        f"Vaqt: {_when()} (Toshkent)\n"
        f"IP: {ip or _UNKNOWN}\n"
        f"Qurilma: {(agent or _UNKNOWN)[:120]}\n"
        "Bu siz boʻlmasangiz, Telegram orqali panelga kirib parolni darhol almashtiring."
    )


def lockout_alert_text(email: str, ip: str) -> str:
    return (
        "⚠️ Oisha paneliga parol bilan koʻp marta xato urinish boʻldi\n"
        f"Email: {mask_email(email)}\n"
        f"IP: {ip or _UNKNOWN}\n"
        "Bu email 15 daqiqaga bloklandi. Bu siz boʻlmasangiz, parolni almashtiring."
    )


def setup_alert_text(email: str, created: bool) -> str:
    action = "oʻrnatildi" if created else "almashtirildi"
    return (
        f"🔑 Oisha paneli uchun parol {action}\n"
        f"Email: {mask_email(email)}\n"
        f"Vaqt: {_when()} (Toshkent)\n"
        "Bu siz boʻlmasangiz, darhol Telegram orqali kirib parolni yana almashtiring."
    )


async def send_owner_alert(text: str) -> bool:
    """Faqat egasining oʻziga (OWNER_ID) bot orqali xabar. Xato kirishni toʻxtatmaydi."""
    try:
        from src.settings import settings

        chat = getattr(settings, "OWNER_ID", None)
        token = os.environ.get("BOT_TOKEN") or getattr(settings, "BOT_TOKEN", None)
        if hasattr(token, "get_secret_value"):
            token = token.get_secret_value()
        if not chat or not token:
            logger.warning("[PANEL-PAROL] OWNER_ID yoki BOT_TOKEN yoʻq, xabar yuborilmadi")
            return False
        from telegram import Bot

        await Bot(token=token).send_message(chat_id=chat, text=text[:4000], disable_web_page_preview=True)
        return True
    except Exception:
        logger.exception("[PANEL-PAROL] Egasiga xabar yuborilmadi")
        return False
