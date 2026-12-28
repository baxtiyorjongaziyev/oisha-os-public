"""Universal Web Authentication Store for Oisha-OS & MetaCAPI Platform.

Supports:
1. Universal Telegram Deep-Link Login (`t.me/jonairobot?start=weblogin_<state>`)
   for ANY Telegram account without requiring @BotFather domain setup.
2. Email + Password login and self-registration (PBKDF2-HMAC-SHA256).
3. Google Sign-In (ID token verification via Google tokeninfo).
"""
from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import os
import pathlib
import secrets
import sqlite3
import time
import urllib.parse
import urllib.request
from typing import Any, Dict, Optional

_DB_PATH = pathlib.Path("data/web_auth_sessions.db")


def _conn() -> sqlite3.Connection:
    _DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(_DB_PATH), timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS tg_login_states (
            state TEXT PRIMARY KEY,
            next_url TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            user_id INTEGER,
            username TEXT,
            first_name TEXT,
            role TEXT,
            created_at REAL NOT NULL,
            expires_at REAL NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS web_users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email TEXT UNIQUE NOT NULL,
            name TEXT NOT NULL,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'targetolog',
            created_at REAL NOT NULL
        )
        """
    )
    conn.execute("CREATE TABLE IF NOT EXISTS session_cutoffs (role TEXT PRIMARY KEY, cutoff INTEGER NOT NULL)")
    return conn


def revoke_role_sessions(role: str) -> int:
    """Reject every session of ``role`` issued up to now, with its unused login approvals."""
    cutoff = int(time.time())
    with contextlib.closing(_conn()) as c, c:
        c.execute("INSERT OR REPLACE INTO session_cutoffs (role, cutoff) VALUES (?, ?)", (role, cutoff))
        c.execute("DELETE FROM tg_login_states WHERE status = 'approved' AND role = ?", (role,))
    return cutoff


def role_session_cutoff(role: str) -> int:
    with contextlib.closing(_conn()) as c:
        row = c.execute("SELECT cutoff FROM session_cutoffs WHERE role = ?", (role,)).fetchone()
    return int(row["cutoff"]) if row else 0


def create_tg_login_state(next_url: str = "/api/marketing/capi/console", ttl: int = 600) -> str:
    """Create a pending Telegram deep-link login state token."""
    state = secrets.token_urlsafe(18)
    now = time.time()
    with _conn() as c:
        c.execute("DELETE FROM tg_login_states WHERE expires_at < ?", (now,))
        c.execute(
            "INSERT INTO tg_login_states (state, next_url, status, created_at, expires_at) VALUES (?, ?, 'pending', ?, ?)",
            (state, next_url, now, now + ttl),
        )
        c.commit()
    return state


def approve_tg_login_state(
    state: str,
    user_id: int,
    username: Optional[str],
    first_name: Optional[str],
    role: str = "targetolog",
) -> Optional[str]:
    """Approve a pending Telegram login state when the user presses Start in @jonairobot."""
    clean_state = str(state or "").strip()
    if not clean_state:
        return None
    now = time.time()
    with _conn() as c:
        row = c.execute(
            "SELECT next_url, expires_at FROM tg_login_states WHERE state = ?",
            (clean_state,),
        ).fetchone()
        if not row or float(row["expires_at"]) < now:
            return None
        c.execute(
            """
            UPDATE tg_login_states
            SET status = 'approved', user_id = ?, username = ?, first_name = ?, role = ?
            WHERE state = ?
            """,
            (int(user_id), str(username or ""), str(first_name or "Foydalanuvchi"), str(role), clean_state),
        )
        c.commit()
        return str(row["next_url"])


def issue_tg_otp_code(
    user_id: int,
    username: Optional[str],
    first_name: Optional[str],
    role: str = "targetolog",
    next_url: str = "/api/marketing/capi/console",
) -> str:
    """Issue a 10-minute 6-digit OTP code in tg_login_states for browser login."""
    now = time.time()
    with _conn() as c:
        c.execute("DELETE FROM tg_login_states WHERE expires_at < ?", (now,))
        # Faol kod boshqa odamniki boʼlsa ustidan yozilmaydi.
        while True:
            code = f"{secrets.randbelow(900000) + 100000}"
            if not c.execute("SELECT 1 FROM tg_login_states WHERE state = ?", (f"otp_{code}",)).fetchone():
                break
        c.execute(
            """
            INSERT OR REPLACE INTO tg_login_states
            (state, next_url, status, user_id, username, first_name, role, created_at, expires_at)
            VALUES (?, ?, 'approved', ?, ?, ?, ?, ?, ?)
            """,
            (f"otp_{code}", next_url, int(user_id), str(username or ""), str(first_name or "Foydalanuvchi"), str(role), now, now + 600),
        )
        c.commit()
    return code


def poll_tg_login_state(state: str) -> Optional[Dict[str, Any]]:
    """Check if a Telegram deep-link login state has been approved and consume it."""
    clean_state = str(state or "").strip()
    if not clean_state:
        return None
    now = time.time()
    with _conn() as c:
        row = c.execute(
            "SELECT * FROM tg_login_states WHERE state = ?",
            (clean_state,),
        ).fetchone()
        if not row:
            return None
        if float(row["expires_at"]) < now:
            c.execute("DELETE FROM tg_login_states WHERE state = ?", (clean_state,))
            c.commit()
            return {"status": "expired"}
        if row["status"] != "approved":
            return {"status": "pending"}
        data = dict(row)
        c.execute("DELETE FROM tg_login_states WHERE state = ?", (clean_state,))
        c.commit()
        return data


def _hash_password(password: str, salt: Optional[str] = None) -> str:
    s = salt or secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), s.encode("utf-8"), 120_000)
    return f"{s}${dk.hex()}"


def _verify_password(password: str, stored: str) -> bool:
    if stored.startswith("bcrypt$"):
        from src.api.owner_password import verify_password
        return verify_password(password, stored)
    if "$" not in stored:
        return False
    salt, _ = stored.split("$", 1)
    expected = _hash_password(password, salt=salt)
    return hmac.compare_digest(expected, stored)


def register_or_login_email(
    email: str,
    password: str,
    name: Optional[str] = None,
    is_register: bool = False,
) -> Optional[Dict[str, Any]]:
    """Authenticate or register a user via Email + Password."""
    clean_email = str(email or "").strip().lower()
    if not clean_email or "@" not in clean_email or len(password or "") < 4:
        return None
    owner_email = os.getenv("OWNER_EMAIL", "baxtiyorjon@jonbranding.uz").strip().lower()
    with _conn() as c:
        row = c.execute("SELECT * FROM web_users WHERE email = ?", (clean_email,)).fetchone()
        if is_register:
            if row:
                if _verify_password(password, str(row["password_hash"])):
                    return dict(row)
                return None
            role = "owner" if clean_email == owner_email else "targetolog"
            display = (name or clean_email.split("@")[0]).strip()
            pw_hash = _hash_password(password)
            cur = c.execute(
                "INSERT INTO web_users (email, name, password_hash, role, created_at) VALUES (?, ?, ?, ?, ?)",
                (clean_email, display, pw_hash, role, time.time()),
            )
            c.commit()
            return {
                "id": int(cur.lastrowid or 1000) + 900_000_000,
                "email": clean_email,
                "name": display,
                "role": role,
            }
        if not row:
            return None
        if not _verify_password(password, str(row["password_hash"])):
            return None
        res = dict(row)
        res["id"] = int(res["id"]) + 900_000_000
        return res


def verify_google_credential(id_token: str) -> Optional[Dict[str, Any]]:
    """Verify Google ID token via Google's official tokeninfo endpoint."""
    tok = str(id_token or "").strip()
    if not tok:
        return None
    url = "https://oauth2.googleapis.com/tokeninfo?" + urllib.parse.urlencode({"id_token": tok})
    try:
        req = urllib.request.Request(url, headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=8) as resp:  # nosec B310
            data = json.loads(resp.read().decode("utf-8"))
        if data.get("email_verified") not in ("true", True):
            return None
        email = str(data.get("email") or "").strip().lower()
        if not email:
            return None
        client_id = os.getenv("GOOGLE_CLIENT_ID", "").strip()
        if client_id and data.get("aud") != client_id:
            return None
        owner_email = os.getenv("OWNER_EMAIL", "baxtiyorjon@jonbranding.uz").strip().lower()
        role = "owner" if email == owner_email else "targetolog"
        display = str(data.get("name") or email.split("@")[0]).strip()
        with _conn() as c:
            row = c.execute("SELECT * FROM web_users WHERE email = ?", (email,)).fetchone()
            if not row:
                cur = c.execute(
                    "INSERT INTO web_users (email, name, password_hash, role, created_at) VALUES (?, ?, '', ?, ?)",
                    (email, display, role, time.time()),
                )
                c.commit()
                uid = int(cur.lastrowid or 1000) + 900_000_000
            else:
                uid = int(row["id"]) + 900_000_000
        return {
            "id": uid,
            "email": email,
            "name": display,
            "role": role,
        }
    except Exception:
        return None


from src.api.web_auth_login_view import (  # noqa: F401
    _GOOGLE_FALLBACK_BTN,
    _LOGIN_HTML_TEMPLATE,
    render_universal_login_html,
)


# ---------------------------------------------------------------------------
# Email + parol bilan kirish (faqat owner yaratgan hisoblar, ochiq roʼyxatdan
# oʼtish yoʼq). Urinishlar soni cheklanadi.
# ---------------------------------------------------------------------------
MIN_PASSWORD_LENGTH = 10
_EMAIL_FAIL_LIMIT = 5
_IP_FAIL_LIMIT = 20
_FAIL_WINDOW_SECONDS = 900
_failures: Dict[str, list] = {}
_DUMMY_HASH = ""


def _recent_failures(key: str, now: float) -> list:
    hits = [t for t in _failures.get(key, []) if now - t < _FAIL_WINDOW_SECONDS]
    if hits:
        _failures[key] = hits
    else:
        _failures.pop(key, None)
    return hits


def login_throttled(email: str, ip: str) -> bool:
    """True when too many failed email/password attempts were made recently."""
    now = time.time()
    if len(_recent_failures(f"e:{email}", now)) >= _EMAIL_FAIL_LIMIT:
        return True
    return len(_recent_failures(f"i:{ip}", now)) >= _IP_FAIL_LIMIT


def record_login_failure(email: str, ip: str) -> None:
    now = time.time()
    _failures.setdefault(f"e:{email}", []).append(now)
    _failures.setdefault(f"i:{ip}", []).append(now)


def clear_login_failures(email: str) -> None:
    _failures.pop(f"e:{email}", None)


def authenticate_email(email: str, password: str) -> Optional[Dict[str, Any]]:
    """Verify an existing account. Never creates accounts."""
    global _DUMMY_HASH
    clean_email = str(email or "").strip().lower()
    if not clean_email or "@" not in clean_email or not password:
        return None
    with _conn() as c:
        row = c.execute("SELECT * FROM web_users WHERE email = ?", (clean_email,)).fetchone()
    if not row or not str(row["password_hash"] or ""):
        # Parol tekshiruvi vaqti hisob bor-yoʼqligini bildirmasligi uchun.
        if not _DUMMY_HASH:
            from src.api.owner_password import hash_password
            _DUMMY_HASH = hash_password(secrets.token_urlsafe(12))
        _verify_password(password, _DUMMY_HASH)
        return None
    if not _verify_password(password, str(row["password_hash"])):
        return None
    res = dict(row)
    res["id"] = int(res["id"]) + 900_000_000
    return res


def set_user_password(
    email: str,
    password: str,
    role: str = "targetolog",
    name: Optional[str] = None,
) -> Dict[str, Any]:
    """Create or update an account (owner-run script only)."""
    clean_email = str(email or "").strip().lower()
    if not clean_email or "@" not in clean_email:
        raise ValueError("email notoʼgʼri")
    if len(password or "") < MIN_PASSWORD_LENGTH:
        raise ValueError(f"parol kamida {MIN_PASSWORD_LENGTH} belgi boʼlishi kerak")
    pw_hash = _hash_password(password)
    display = (name or clean_email.split("@")[0]).strip()
    with _conn() as c:
        row = c.execute("SELECT id FROM web_users WHERE email = ?", (clean_email,)).fetchone()
        if row:
            c.execute(
                "UPDATE web_users SET password_hash = ?, role = ? WHERE email = ?",
                (pw_hash, role, clean_email),
            )
        else:
            c.execute(
                "INSERT INTO web_users (email, name, password_hash, role, created_at) VALUES (?, ?, ?, ?, ?)",
                (clean_email, display, pw_hash, role, time.time()),
            )
        c.commit()
    return {"email": clean_email, "role": role, "created": row is None}
