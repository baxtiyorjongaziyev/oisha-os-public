"""Bind queued writes to the original authorization scope, independent of lead ownership."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

from fastapi import HTTPException

from src.api.rbac import Permission, Principal, Role, has_permission
from .. import seller_field
from ..staff_changes import StaffChangesUnavailable


def journal(principal, field_enum):
    mode = "full" if field_enum is None else "seller"
    return {"field_enum": field_enum, "actor": principal.subject,
            "actor_scope": f"{mode}:{principal.auth_type}"}


def _proxy_access(actor, full):
    from src.api.security import _auth_setting

    roles = json.loads(_auth_setting("OISHA_PROXY_ROLE_MAP_JSON") or "{}")
    role = Role(roles[actor].strip().lower())
    current = Principal(actor, role, "trusted_proxy")
    return (has_permission(current, Permission.LEAD_WRITE)
            and has_permission(current, Permission.LEAD_READ_ALL) == full)


def _allowed(operation):
    base = json.loads(operation["base"])
    actor = operation["actor"]
    marker = base.get("actor_scope")
    # An untagged legacy entry cannot prove its author had full access.
    if not isinstance(actor, str) or not actor or not isinstance(marker, str):
        return False
    mode, _, auth = marker.partition(":")
    if auth == "trusted_proxy" and not _proxy_access(actor, mode == "full"):
        return False
    if mode == "full":
        return auth in {"session", "trusted_proxy", "bearer"}
    expected = base.get("seller_enum")
    if mode != "seller" or type(expected) is not int or expected <= 0:
        return False
    if auth == "session":
        from ..team_roster import DEFAULT_DB_PATH

        # Delayed writes must not silently fall back to the static roster.
        if not Path(DEFAULT_DB_PATH).is_file():
            return False
        if not actor.isascii() or not actor.isdecimal() or not seller_field.is_mapped_seller(int(actor)):
            return False
    elif auth != "trusted_proxy":
        return False
    return seller_field.seller_enum(Principal(actor, Role.SELLER, auth)) == expected


async def verify(store, operation, state, *, sent=False):
    """Check after claiming and again before accepting a readback. Never retry a revoked write."""
    try:
        allowed = await asyncio.to_thread(_allowed, operation)
    except (HTTPException, StaffChangesUnavailable, KeyError, TypeError, ValueError, AttributeError, OSError):
        allowed = False
    if allowed:
        return True
    reason = "actor_review_required" if sent or state == "uncertain" else "actor_access_changed"
    await store.transition(operation["id"], state, "conflict", reason)
    return False
