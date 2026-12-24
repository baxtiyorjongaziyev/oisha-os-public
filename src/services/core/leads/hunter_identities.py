"""Resolve every binding under the Hunter claim before disclosing or writing a deal."""
import json

from ..crm.amocrm.phone_lookup import PhoneLookupError
from .hunter import _CLOSED_STATUSES


class IdentityConflict(PhoneLookupError):
    reason = "identity_conflict"


async def binding(sql, keys):
    rows = await sql(
        """SELECT DISTINCT lead_id FROM hunter_keys
           WHERE key IN (SELECT value FROM json_each(?)) AND lead_id IS NOT NULL""",
        [json.dumps(keys)],
    )
    if not rows:
        return None
    lead_id = rows[0]["lead_id"]
    if len(rows) != 1 or type(lead_id) is not int or lead_id <= 0:
        raise IdentityConflict
    return lead_id


def _open(lead, expected):
    if (not isinstance(lead, dict) or type(lead.get("id")) is not int
            or lead["id"] != expected or lead.get("is_deleted")
            or type(lead.get("status_id")) is not int or lead["status_id"] <= 0):
        raise PhoneLookupError
    return lead["status_id"] not in _CLOSED_STATUSES


async def resolve(writer, keys, is_dm):
    # Each key can carry a different history. Recency cannot establish identity.
    ids = {await writer._known_lead([key]) for key in keys}
    ids.discard(None)
    current = None
    for lead_id in sorted(ids):
        try:
            lead = await writer.amocrm.get_lead(lead_id)
            if lead is None and len(ids) == 1:
                if is_dm and not any(key.startswith("user:") for key in keys):
                    return None, None
                return None, "lead_check_failed"
            active = _open(lead, lead_id)
        except Exception as exc:
            if len(ids) > 1:
                raise IdentityConflict from exc
            if isinstance(exc, PhoneLookupError):
                raise
            raise PhoneLookupError from exc
        if active:
            if current is not None:
                raise IdentityConflict
            current = lead_id
    return current, None
