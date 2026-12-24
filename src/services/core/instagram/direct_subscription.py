"""Add inbound messages only to the existing authenticated Oisha CRM destination."""
import hmac
import logging
from urllib.parse import parse_qs, urlsplit

import requests

log = logging.getLogger(__name__)


def _owned(row, secret):
    dest = urlsplit(row.get("destination") or "")
    if (not secret or row.get("disabled") is not False or dest.scheme != "https"
            or dest.netloc != "oisha.jonbranding.uz" or dest.path.rstrip("/") != "/webhook/amocrm"
            or dest.fragment):
        return False
    params = parse_qs(dest.query, keep_blank_values=True)
    return (list(params) == ["token"] and len(params["token"]) == 1
            and hmac.compare_digest(params["token"][0], secret))


async def _read(crm, secret):
    payload = await crm._send(requests.get, "/api/v4/webhooks", idempotent=True)
    hooks = payload["_embedded"]["webhooks"]
    if len(hooks) != payload.get("_total_items", len(hooks)) or (payload.get("_links") or {}).get("next"):
        return None
    matches = [row for row in hooks if _owned(row, secret)]
    if len(matches) != 1:
        return None
    actions = matches[0].get("settings")
    if isinstance(actions, list) and actions and all(isinstance(a, str) and a for a in actions):
        return matches[0]
    return None


async def ensure_messages(crm, secret, wanted=("add_message",)):
    """Never create a new destination, enable a disabled one or clear other events."""
    if not secret:
        return False
    current = await _read(crm, secret)
    if not current:
        return False
    missing = [event for event in wanted if event not in current["settings"]]
    if not missing:
        return True
    if await _read(crm, secret) != current:
        return False
    desired = {"destination": current["destination"], "settings": [*current["settings"], *missing]}
    try:
        await crm._send(requests.post, "/api/v4/webhooks", json=desired, idempotent=False)
    except Exception as exc:  # noqa: BLE001 - do not expose webhook payloads
        log.warning("IG Direct subscription checking result: %s", type(exc).__name__)
    after = await _read(crm, secret)
    return bool(after and after["destination"] == desired["destination"]
                and set(desired["settings"]) <= set(after["settings"]))
