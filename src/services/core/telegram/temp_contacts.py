"""Temporary Telegram contacts used to resolve a phone number to a user.

Telegram only lets a userbot reach a phone number after importing it as a
contact. Every import must be undone, otherwise the owner's address book fills
up with "Oisha Lookup" entries.
"""

from __future__ import annotations

import asyncio
import logging
import random
from typing import Any

logger = logging.getLogger(__name__)

TEMP_CONTACT_NAME = "Oisha Lookup"


class TelegramLookupLimited(RuntimeError):
    """Telegram refused the lookup for now. It does not mean "no such user"."""


def is_flood_error(exc: BaseException) -> bool:
    text = f"{type(exc).__name__} {exc}".lower()
    return isinstance(exc, TelegramLookupLimited) or "flood" in text or "wait of" in text


async def _find_saved_contact(client: Any, phone: str) -> Any:
    """Return the saved contact with this phone, or None."""
    from telethon.tl import functions

    digits = phone.replace("+", "")
    book = await client(functions.contacts.GetContactsRequest(hash=0))
    for user in getattr(book, "users", None) or []:
        if (getattr(user, "phone", "") or "").replace("+", "") == digits:
            return user
    return None


async def import_temp_contact(client: Any, phone: str) -> tuple[Any, bool]:
    """Import ``phone`` as a temporary contact.

    Returns ``(user, newly_imported)``. ``newly_imported`` is False when the
    number was already in the address book, so the caller must not delete it.
    """
    from telethon.tl import functions, types

    # ImportContactsRequest OVERWRITES the saved name of an existing contact.
    # If the number is already known, return that user and never import.
    try:
        existing = await client.get_entity(phone if phone.startswith("+") else "+" + phone)
        if existing is not None:
            return existing, False
    except Exception as exc:
        if is_flood_error(exc):
            raise

    # get_entity can miss a saved contact (empty entity cache after restart).
    # Check the real address book so an existing name is never overwritten.
    try:
        saved = await _find_saved_contact(client, phone)
    except Exception as exc:
        if is_flood_error(exc):
            raise
        logger.warning("[TEMP_CONTACT] Address book check failed: %s", exc)
        return None, False
    if saved is not None:
        return saved, False

    contact = types.InputPhoneContact(
        client_id=random.randrange(-(2**63), 2**63),
        phone=phone.replace("+", ""),
        first_name=TEMP_CONTACT_NAME,
        last_name="",
    )
    result = await client(functions.contacts.ImportContactsRequest(contacts=[contact]))
    users = list(getattr(result, "users", None) or [])
    if not users:
        if getattr(result, "retry_contacts", None):
            raise TelegramLookupLimited("contact import limit reached")
        return None, False
    imported = getattr(result, "imported", None)
    # Older mocks/clients may not expose ``imported``; treat that as new.
    newly_imported = True if imported is None else bool(imported)
    return users[0], newly_imported


async def delete_temp_contact(
    client: Any, user_id: int | None, *, attempts: int = 3, delay: float = 1.0
) -> bool:
    """Delete a temporary contact, retrying transient failures."""
    if not user_id:
        return True
    from telethon.tl import functions

    for attempt in range(1, attempts + 1):
        try:
            await client(functions.contacts.DeleteContactsRequest(id=[int(user_id)]))
            return True
        except Exception as exc:
            if attempt == attempts:
                logger.warning(
                    "[TEMP_CONTACT] Could not delete temporary contact %s: %s",
                    user_id,
                    exc,
                )
                return False
            await asyncio.sleep(delay * attempt)
    return False
