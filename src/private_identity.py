"""Private identity values (staff phones, Telegram/amoCRM IDs, exclusion lists).

This repository may be public, so real people's numbers and IDs are never written
in code. They are read once from JSON:

1. ``OISHA_PRIVATE_IDENTITY_JSON``  - the JSON document itself, or
2. ``OISHA_PRIVATE_IDENTITY_FILE``  - path to a JSON file, or
3. ``data/private_identity.json``   - default path (git-ignored).

Every key and its type is listed in ``config/private_identity.example.json``.

A missing value fails safely: phones are empty, lists are empty, and IDs become a
key-specific negative number. That number never equals a real user or amoCRM ID and,
unlike 0 or None, never equals another missing or unset ID.

Staff names, usernames, work emails and internal chat IDs are written in code as
neutral stand-ins inside ``real_text()`` / ``real_id()``. The ``alias.<stand-in>`` keys
hold the real spelling, so the running program sees real values and the repository
does not. Without a private file the stand-ins stay: they match nobody and no chat.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import zlib
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Pattern, Tuple

logger = logging.getLogger("PrivateIdentity")

DEFAULT_PATH = Path(__file__).resolve().parents[1] / "data" / "private_identity.json"


@lru_cache(maxsize=1)
def _load() -> Dict[str, Any]:
    raw = os.getenv("OISHA_PRIVATE_IDENTITY_JSON", "").strip()
    source = "OISHA_PRIVATE_IDENTITY_JSON"
    try:
        if not raw:
            path = Path(os.getenv("OISHA_PRIVATE_IDENTITY_FILE", "").strip() or DEFAULT_PATH)
            source = str(path)
            raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except FileNotFoundError:
        logger.error("[PRIVATE_IDENTITY] %s not found: staff IDs and phones are unset", source)
        return {}
    except (OSError, ValueError) as exc:
        # Only the error type: a JSON error message can quote the private document.
        logger.error("[PRIVATE_IDENTITY] %s is unreadable (%s)", source, type(exc).__name__)
        return {}
    if not isinstance(data, dict):
        logger.error("[PRIVATE_IDENTITY] %s must be a JSON object", source)
        return {}
    return data


def _missing(key: str, value: Any) -> None:
    if value is not None:
        logger.error("[PRIVATE_IDENTITY] %s has a wrong type", key)
    elif _load():
        logger.warning("[PRIVATE_IDENTITY] %s is not set", key)


def private_int(key: str) -> int:
    """Real ID, or a key-specific negative placeholder that matches nobody."""
    value = _load().get(key)
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    _missing(key, value)
    return -(zlib.crc32(key.encode()) % 900_000) - 1


def private_str(key: str) -> str:
    """The same ID as text, for comparisons with ``str(id)``."""
    return str(private_int(key))


def private_phone(key: str) -> str:
    value = _load().get(key)
    if isinstance(value, str) and value:
        return value
    _missing(key, value)
    return ""


private_text = private_phone


def private_list(key: str) -> List[Any]:
    value = _load().get(key)
    if isinstance(value, list):
        return list(value)
    _missing(key, value)
    return []


@lru_cache(maxsize=1)
def _aliases() -> Tuple[Optional[Pattern[str]], Dict[str, str]]:
    table: Dict[str, str] = {}
    numbers, words = [], []
    for key, value in _load().items():
        if not key.startswith("alias."):
            continue
        stand_in, real = key[len("alias."):], value.strip() if isinstance(value, str) else ""
        if not stand_in or not real:
            _missing(key, value or None)
        elif stand_in.isdigit():
            numbers.append(stand_in)
            table[stand_in] = real
        else:
            for form in (str.lower, str.capitalize, str.upper):
                words.append(form(stand_in))
                table[form(stand_in)] = form(real)
    if not table:
        if _load():
            logger.warning("[PRIVATE_IDENTITY] no alias.* values: staff names stay neutral")
        return None, table
    parts = [re.escape(w) for w in sorted(words, key=len, reverse=True)]
    # A chat ID appears bare or with Telegram's -100 prefix, never inside a longer number.
    parts += [rf"(?:(?<!\d)|(?<=(?<!\d)100)){n}(?!\d)" for n in numbers]
    return re.compile("|".join(parts)), table


def real_text(text: str) -> str:
    """Replace neutral stand-ins with the private names, emails and chat IDs."""
    pattern, table = _aliases()
    return pattern.sub(lambda m: table[m[0]], text) if pattern else text


def real_id(chat_id: int) -> int:
    """The private chat ID behind a neutral one (sign and -100 prefix are kept)."""
    return int(real_text(str(chat_id)))


def copy_real_text(source: Path, target: Path) -> None:
    """Copy a prompt file with the private names in place of the stand-ins."""
    target.write_text(real_text(source.read_text(encoding="utf-8")), encoding="utf-8")
    shutil.copystat(source, target)
