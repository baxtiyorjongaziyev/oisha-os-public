"""Stored seller chats as deal card dialogs. The route has already proved access to the deal."""
from __future__ import annotations

from . import data, enabled, intake

PAGE = 50
WRITE_THERE = "Bu suhbatga javobni oʻz Telegramingizdan yozing."
_FILES = {"photo": "Rasm", "voice": "Ovozli xabar", "audio": "Audio", "video": "Video", "video_note": "Video",
          "document": "Fayl", "sticker": "Stiker", "location": "Joylashuv", "contact": "Kontakt"}


def _message(row):
    label = _FILES.get(row["kind"], "")
    return {"id": str(row["message"]), "at": row["at"], "side": row["side"],
            "text": row["text"] or label or "Xabar", "file": label if row["text"] else ""}


def _seller(number) -> str:
    from ..team_roster import get_active_staff

    return next((member.name for member in get_active_staff() if member.tg_user_id == number), "sotuvchi")


async def _card(db, link, principal, page):
    rows, more = await data.messages(db, link["seller"], link["chat"], page, PAGE)
    return {"id": f"seller-{link['id']}", "channel": f"Telegram, {_seller(link['seller'])}",
            "messages": [_message(row) for row in rows], "more": more, "problem": "",
            "reply": {"on": False, "why": WRITE_THERE}, "advice": link["id"],
            "mine": principal.subject == str(link["seller"])}


async def _links(db, lead_id):
    """A person the owner excluded later disappears from the card at once."""
    from ..privacy_exclusions import is_private_contact

    lead = await db.get("leads", lead_id)
    if not lead or intake.excluded(lead):
        return []
    return [link for link in await data.links_for(db, lead_id)
            if not is_private_contact(user_id=link["chat"])]


async def cards(lead_id, principal) -> list[dict]:
    if not enabled():
        return []
    db = await data.store()
    return [await _card(db, link, principal, 1) for link in await _links(db, lead_id)]


async def find(lead_id, link_id):
    if not enabled():
        return None
    return next((x for x in await _links(await data.store(), lead_id) if x["id"] == link_id), None)


async def older(lead_id, card_id, principal, page):
    link = await find(lead_id, int(card_id[7:])) if card_id[7:].isdecimal() else None
    return await _card(await data.store(), link, principal, page) if link else None
