"""Explain a deal locked by an edit the viewer may not see, without showing that edit."""
from __future__ import annotations

import json

from . import journal

WAITING = ("Bu bitimda avval kiritilgan boshqa oʻzgarish amoCRMʼga yuborilishini kutmoqda. "
           "Sizdan hech narsa talab qilinmaydi. Kartani keyinroq yangilang, "
           "tungi oʻzgarishlar 07:00 dan keyin yuboriladi. "
           "Uzoq davom etsa, rahbarga bitim raqamini ayting.")
REVIEW = ("Bu bitimda avval kiritilgan boshqa oʻzgarish toʻxtab qolgan. "
          "Uni rahbar hal qiladi. Rahbarga shu bitim raqamini ayting.")
NOT_SAVED = "Oʻzgarishingiz saqlanmadi. "
OWN = "Bu bitimdagi oldingi oʻzgarish hali yakunlanmagan."
UNKNOWN = "Oʻzgarish saqlangani tasdiqlanmadi. Kartani yangilab, qayta tekshiring."


async def hidden(store, lead_id) -> str | None:
    """Text for any open edit on the deal. Only its state is read."""
    rows = await store.sql(
        """SELECT state FROM parallel_crm_outbox WHERE lead_id=?
           AND state IN ('queued','sending','uncertain','conflict') LIMIT 1""", [lead_id])
    if not rows:
        return None
    return REVIEW if rows[0]["state"] == "conflict" else WAITING


async def refusal(store, lead_id, request_id, patch, access):
    """After a failed insert: (saved operation, None) or (None, (status, message))."""
    own = await journal.current(store, lead_id, access)
    if own and own["id"] == request_id:
        # The insert may have worked although its answer failed. Another patch under
        # the same ID was not saved, so it must not look accepted.
        saved = await store.operation(request_id, **access)
        if saved and json.loads(saved["patch"]) == patch:
            return own, None
        return None, (409, "Request ID conflict")
    if own:
        return None, (409, NOT_SAVED + OWN)
    text = await hidden(store, lead_id)
    return None, ((409, NOT_SAVED + text) if text else (503, UNKNOWN))
