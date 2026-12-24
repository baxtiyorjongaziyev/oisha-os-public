"""Sales eligibility and reply evidence for private Telegram handoffs."""
import re

from src.services.core.crm.privacy_exclusions import is_private_contact
from src.services.core.crm.stage_sla import SALES_GROUP_ID

TOPIC_ID = 1020
AGREED, DEFERRED, NEEDS_SELLER = "Mijoz rozi:", "Oisha keyinga qoldirdi:", "Sotuvchi javobi kerak"
_REQUEST = re.compile(
    r"\b(?:narx\w*|qancha|nechpul|xizmat\w*|logotip\w*|logo|brending\w*|brandbook\w*|"
    r"dizayn\w*|neyming\w*|qadoq\w*|patent\w*|buyurtma\w*|номлаш|нарх\w*|қанча|"
    r"логотип\w*|брендинг\w*|дизайн\w*|стоимост\w*|цена|цены|сколько стоит|заказать)\b", re.I)


def topic():
    return {"chat_id": SALES_GROUP_ID, "message_thread_id": TOPIC_ID}


def customer(row):
    if is_private_contact(user_id=row["chat_id"], username=row.get("username"), lead_id=row.get("lead_id")):
        return False
    return bool(row.get("lead_id") or _REQUEST.search(row.get("client_text") or ""))


def needs_person(row):
    """Oisha javob yozgan boʻlsa ham bu kartani faqat odam yopadi."""
    return str(row.get("reason") or "").startswith((AGREED, DEFERRED))


def merge(old, new):
    """Kutayotgan kelishuv yoki savol yangi sabab ostida yoʻqolib ketmasin."""
    if not needs_person({"reason": old}):
        return new if new == NEEDS_SELLER or needs_person({"reason": new}) else old
    return old if new in old else f"{old[:130]} · {new}"[:200]


def followup(row, text):
    original = row.get("client_text") or ""
    if not row.get("lead_id") and _REQUEST.search(original) and not _REQUEST.search(text):
        return original
    return text[:900]


def transferable(lead, previous):
    from src.services.core.leads import owner_claim as offers

    if offers.eligible(lead):
        return True
    if not previous or previous not in offers.SELLER_ENUMS or offers.seller_slug(lead) != previous:
        return False
    tags = lead["_embedded"]["tags"]
    if not any(t["name"].lower() == previous for t in tags):
        return False
    clean = {**lead, "_embedded": {**lead["_embedded"], "tags": [
        t for t in tags if t["name"].lower() != previous]},
        "custom_fields_values": [f for f in lead.get("custom_fields_values") or []
                                 if f["field_id"] != offers.SELLER_FIELD_ID]}
    return offers.eligible(clean)


async def answered(pool, row):
    """Catch a reply sent before the model finished or through the CRM bridge."""
    if row.get("claimed_at"):
        return False
    try:
        rows = await pool.execute(
            """SELECT 1 FROM tg_amo_messages WHERE account_key='owner' AND tg_user_id=?
               AND direction IN ('tg_out','amo_out') AND created_at>datetime(?, 'unixepoch') LIMIT 1""",
            [row["chat_id"], row["created_at"]])
    except Exception as exc:
        if "no such table" not in str(exc).lower():
            raise
        return False
    return bool(rows)
