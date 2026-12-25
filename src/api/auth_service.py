"""Authentication helpers extracted from api_server.py.

Pure, testable functions for Telegram-login hash verification and the session
JWT. Route handlers keep the HTTP/cookie orchestration and delegate the crypto
here, so the security-critical logic lives in one place with no framework deps.
"""
from __future__ import annotations

import hashlib
import hmac
import html
import time
from typing import Any, Dict, Optional

import jwt
import logging
logger = logging.getLogger(__name__)

# Limit browser sessions to twelve hours. A fresh Telegram login can renew it.
SESSION_TTL_SECONDS = 12 * 60 * 60
# Egasining qarori (2026-12-25): faqat oʻzining Telegram orqali kirishi 30 kun saqlanadi.
OWNER_SESSION_TTL_SECONDS = 30 * 24 * 60 * 60
# Telegram login payloads older than this are rejected (replay protection).
TELEGRAM_AUTH_MAX_AGE_SECONDS = 86400
_MIN_SESSION_SECRET_BYTES = 32
SUPPORTED_BROWSER_ROLES = frozenset({"owner", "admin", "seller", "targetolog", "viewer"})


def build_telegram_data_check_string(fields: Dict[str, Optional[str]]) -> str:
    """Build Telegram's data-check-string: sorted ``key=value`` lines."""
    parts = [f"{key}={val}" for key, val in sorted(fields.items()) if val is not None]
    return "\n".join(parts)


def verify_telegram_hash(
    fields: Dict[str, Optional[str]], bot_token: str, provided_hash: str
) -> bool:
    """Return True iff ``provided_hash`` matches Telegram's HMAC over ``fields``.

    Uses a constant-time comparison to avoid timing leaks.
    """
    data_check_string = build_telegram_data_check_string(fields)
    secret_key = hashlib.sha256(bot_token.encode()).digest()
    expected_hash = hmac.new(
        secret_key, data_check_string.encode(), hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(expected_hash, provided_hash or "")


def is_auth_date_fresh(
    auth_date: Optional[int], max_age_seconds: int = TELEGRAM_AUTH_MAX_AGE_SECONDS
) -> bool:
    """Return True if the Telegram ``auth_date`` is within the replay window.

    A missing ``auth_date`` fails closed (no replay protection → reject). A
    small negative tolerance absorbs clock drift while still rejecting
    implausible future timestamps.
    """
    if not auth_date:
        return False
    diff = time.time() - int(auth_date)
    return -300 <= diff <= max_age_seconds


def sanitize_display_text(value: Optional[str], *, max_length: int = 120) -> str:
    """Escape untrusted Telegram profile text before it reaches HTML templates."""
    return html.escape(str(value or "").strip()[:max_length], quote=True)


def normalize_session_role(role: str) -> str:
    """Issue browser roles only; unknown or machine roles fail safe to viewer."""
    candidate = str(role or "").strip().lower()
    return candidate if candidate in SUPPORTED_BROWSER_ROLES else "viewer"


def _strong_session_secret(secret: str) -> str:
    candidate = str(secret or "").strip()
    if len(candidate.encode("utf-8")) < _MIN_SESSION_SECRET_BYTES:
        raise ValueError("Session signing secret must be at least 32 bytes")
    return candidate


def session_ttl(user_id: Any, role: Any, auth_method: Optional[str] = None) -> int:
    """30 days for the owner's own Telegram account; 12 hours for everyone else and for passwords."""
    from src.settings import settings

    owner_id = str(getattr(settings, "OWNER_ID", "") or "").strip()
    is_owner = role == "owner" and owner_id not in ("", "0") and str(user_id) == owner_id
    return OWNER_SESSION_TTL_SECONDS if is_owner and not auth_method else SESSION_TTL_SECONDS


SELLER_PATH_PREFIXES = "/api/seller-panel,/api/crm/parallel"


def issue_session_jwt(
    *,
    user_id: int,
    username: Optional[str],
    first_name: Optional[str],
    role: str,
    secret: str,
    ttl_seconds: int = SESSION_TTL_SECONDS,
    auth_method: Optional[str] = None,
) -> str:
    """Encode the signed session token stored in the ``oisha_token`` cookie."""
    clean_secret = _strong_session_secret(secret)

    now = int(time.time())
    payload = {
        "sub": str(user_id),
        "username": sanitize_display_text(username, max_length=64),
        "first_name": sanitize_display_text(first_name),
        "role": normalize_session_role(role),
        "iat": now,
        "exp": now + max(60, int(ttl_seconds)),
    }
    if auth_method:
        # "pwd": email + parol sessiyasi; parolni almashtirishga Telegram kerak.
        payload["amr"] = str(auth_method)[:16]
    if payload["role"] == "seller":
        # Baʼzi eski /api/* yoʼllarda rol tekshiruvi yoʼq: sotuvchi sessiyasi
        # faqat oʼz paneliga va CRM nusxasi konsoliga yetadi (ikkalasi ham
        # sotuvchini «Sotuvchi» maydoni boʼyicha ajratadi).
        payload["path_prefix"] = SELLER_PATH_PREFIXES
    return jwt.encode(payload, clean_secret, algorithm="HS256")


def session_revoked(payload: Dict[str, Any]) -> bool:
    """True when the owner signed out everywhere after this session was issued."""
    if str(payload.get("role") or "").strip().lower() != "owner":
        return False
    from src.api.web_auth_store import role_session_cutoff

    cutoff = role_session_cutoff("owner")
    return bool(cutoff) and int(payload.get("iat") or 0) <= cutoff


def decode_session_jwt(token: str, secret: str) -> Optional[Dict[str, Any]]:
    """Decode/verify a session token; return the payload or None if invalid."""
    try:
        clean_secret = _strong_session_secret(secret)
        payload = jwt.decode(token, clean_secret, algorithms=["HS256"])
        return None if session_revoked(payload) else payload
    except Exception:
        logger.error("Exception handled in %s", __name__, exc_info=True)
        return None


def issue_widget_jwt(
    *,
    session_id: str,
    secret: str,
    ttl_seconds: int = 86400,
) -> str:
    """Issue a scoped short-lived JWT for web chat widget visitors (chat scope only)."""
    clean_secret = _strong_session_secret(secret)
    now = int(time.time())
    payload = {
        "sub": f"widget_{session_id}",
        "session_id": str(session_id),
        "role": "widget_guest",
        "scopes": ["chat:read", "chat:write"],
        "iat": now,
        "exp": now + max(60, int(ttl_seconds)),
    }
    return jwt.encode(payload, clean_secret, algorithm="HS256")


def decode_widget_jwt(token: str, secret: str) -> Optional[Dict[str, Any]]:
    """Verify and decode a widget chat JWT."""
    try:
        clean_secret = _strong_session_secret(secret)
        payload = jwt.decode(token, clean_secret, algorithms=["HS256"])
        if "chat:write" in payload.get("scopes", []) or payload.get("role") == "widget_guest":
            return payload
        return None
    except Exception:
        return None
