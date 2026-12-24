"""“Umumiy tekshiruv” guruhidagi bitta rasmni oʻqish (faqat oʻqish, diskka yozmaydi).

`download_media` serverda papka (MCP Roots) talab qiladi va rasmni diskda qoldiradi. Nom
tekshiruvi uchun rasmning oʻzi yetarli, shuning uchun u toʻgʻridan-toʻgʻri javobda qaytadi.
Boshqa chatlardan hech narsa bermaydi.
"""
from __future__ import annotations

import asyncio
from typing import Any
from src.private_identity import real_id

GROUP_ID = real_id(-1009000001016)  # name_checks.tekshiruv_group.TEKSHIRUV_GROUP_ID (testda solishtiriladi)
MAX_BYTES = 8 * 1024 * 1024
TIMEOUT = 25


async def fetch(client: Any, group: Any, message_id: int) -> tuple[bytes, str]:
    """(baytlar, mime). Rasm boʻlmasa yoki juda katta boʻlsa ValueError."""
    msg = await client.get_messages(group, ids=int(message_id))
    if msg is None:
        raise ValueError("message not found")
    file = getattr(msg, "file", None)
    mime = getattr(file, "mime_type", None) or ""
    if getattr(msg, "web_preview", None) is not None or getattr(msg, "sticker", None) is not None:
        raise ValueError("message has no photo")
    if not (getattr(msg, "photo", None) or mime.startswith("image/")):
        raise ValueError("message has no photo")
    if int(getattr(file, "size", None) or 0) > MAX_BYTES:
        raise ValueError("photo is too large")
    data = await client.download_media(msg, file=bytes)
    if not data or len(data) > MAX_BYTES:
        raise ValueError("photo is unavailable")
    return data, mime if mime.startswith("image/") else "image/jpeg"


def register() -> None:
    from mcp.server.fastmcp import Image
    from telegram_mcp.runtime import ToolAnnotations, get_client, mcp, resolve_entity

    @mcp.tool(
        annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False), structured_output=False,
    )
    async def tekshiruv_photo(message_id: int):  # qaytish turi yozilmaydi: FastMCP uni bu yerda topa olmaydi
        """Show one photo from the team's name-check group ("Umumiy tekshiruv"). Never sends."""
        client = get_client()
        group = await resolve_entity(GROUP_ID, client)
        data, mime = await asyncio.wait_for(fetch(client, group, message_id), TIMEOUT)
        return Image(data=data, format=mime.split("/", 1)[1])
