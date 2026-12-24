"""Resolve active seller identities for private website requests, without exposing staff IDs."""
from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import stat
from collections import Counter
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from fastapi import HTTPException

from src.api.rbac import Principal, Role
from src.services.core.crm import team_roster
from src.services.core.crm.seller_field import seller_enum

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Seller:
    subject: str
    name: str
    key: str


def _accounts(path: Path) -> dict[str, str]:
    # A roster fallback to static records cannot authorize access by itself.
    if not stat.S_ISREG(path.lstat().st_mode):
        raise OSError("Unavailable roster")
    with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        rows = db.execute("SELECT slug,role FROM crm_seller_accounts").fetchall()
        changes = db.execute("SELECT 1 FROM sqlite_master WHERE name='team_staff_changes'").fetchone()
        if changes and db.execute(
            "SELECT 1 FROM team_staff_changes WHERE action IS NULL OR action NOT IN ('left','hired') LIMIT 1"
        ).fetchone():
            raise ValueError("Unknown staff change")
    accounts = {str(slug).strip().lower(): role for slug, role in rows}
    if len(accounts) != len(rows):
        raise ValueError("Ambiguous accounts")
    return accounts


def _active() -> dict[str, Seller]:
    path = Path(team_roster.DEFAULT_DB_PATH)
    accounts = _accounts(path)
    members = team_roster.get_active_staff(db_path=str(path))
    former = team_roster.former_staff_tg_ids(db_path=str(path))
    subjects = Counter(m.tg_user_id for m in members)
    slugs = Counter(m.slug for m in members)
    result = {}
    for member in members:
        uid, slug = member.tg_user_id, member.slug
        if type(uid) is not int or uid <= 0 or uid in former or subjects[uid] != 1:
            continue
        if member.role != "seller" or slugs[slug] != 1 or accounts.get(slug) != "seller":
            continue
        try:
            enum = seller_enum(Principal(str(uid), Role.SELLER, "session"))
        except HTTPException:
            continue
        if type(enum) is not int or not 0 < enum < 2**63:
            continue
        key = hashlib.sha256(json.dumps([slug, uid, enum]).encode()).hexdigest()
        result[key] = Seller(str(uid), member.name, key)
    return result


def directory() -> dict[str, Seller]:
    try:
        return _active()
    except (OSError, sqlite3.Error, RuntimeError, TypeError, ValueError, AttributeError, LookupError) as exc:
        logger.warning("Website callback roster unavailable: %s", type(exc).__name__)
        return {}
