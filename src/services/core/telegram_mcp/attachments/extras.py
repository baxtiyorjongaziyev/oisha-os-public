"""Fayldan boshqa turlar: stiker, GIF qidiruv, joylashuv, zar, chek-list, ovoz berish, hikoya, profil rasmi."""
from __future__ import annotations

import asyncio
import base64
import json
from typing import Any

from . import convert
from .base import MediaError, ToolSpec, clean, connect, find_chat, sent
from .send import SOURCE_HELP, build_media, deliver
from .sources import open_source, to_disk, workdir

DICE = ("🎲", "🎯", "🏀", "⚽", "🎳", "🎰")


def remember(document: Any) -> str:
    """Topilgan stiker yoki GIF uchun belgi: yuborishga kerakli hamma narsa shu matnning oʻzida.

    Server xotirasiga tayanmaydi: qayta yonsa ham, soʻrov boshqa jarayonga tushsa ham ishlaydi. Matn boʻlgani
    uchun uzun raqam yoʻlda yaxlitlanib ham ketmaydi. Belgi faqat shu akkaunt ichida ishlaydi, kirish kaliti emas.
    """
    reference = base64.urlsafe_b64encode(document.file_reference or b"").decode().rstrip("=")
    return f"{document.id}.{document.access_hash}.{reference}"


def recall(token: int | str, tool: str) -> Any:
    from telethon.tl import types

    try:
        number, access_hash, reference = str(token).strip().split(".")
        return types.InputDocument(id=int(number), access_hash=int(access_hash), file_reference=base64.b64decode(
            reference + "=" * (-len(reference) % 4), altchars=b"-_", validate=True))
    except ValueError:
        raise MediaError(f"Bu belgi notoʻgʻri. {tool} bilan qidirib, chiqqan belgini toʻliq koʻchiring.") from None


def _emoji(document: Any) -> str:
    return next((a.alt for a in document.attributes if getattr(a, "alt", None)), "")


async def _send_found(chat_id: int | str, document: Any, kind: str, reply_to: int | None, silent: bool) -> str:
    from telethon import errors
    from telethon.utils import get_input_media

    client = await connect()
    chat = await find_chat(client, chat_id)
    try:
        message = await client.send_file(chat, get_input_media(document), reply_to=reply_to, silent=silent or None)
    except (errors.FileReferenceExpiredError, errors.FileReferenceInvalidError, errors.MediaEmptyError):
        raise MediaError("Bu belgi eskirgan. Qayta qidirib, yangisini oling.") from None
    return sent(message, kind)


async def send_sticker(chat_id: int | str, file_path: str | None = None, sticker_id: str | int | None = None,
                       emoji: str = "🙂", reply_to: int | None = None, silent: bool = False) -> str:
    if (file_path is None) == (sticker_id is None):
        raise MediaError("sticker_id yoki file_path dan bittasini bering.")
    if sticker_id is not None:
        return await _send_found(chat_id, recall(sticker_id, "get_stickers"), "sticker", reply_to, silent)
    return await deliver(chat_id, str(file_path), "sticker", emoji=emoji, reply_to=reply_to, silent=silent)


send_sticker.__doc__ = f"""Send a sticker: either sticker_id from get_stickers, or any image as file_path.

    {SOURCE_HELP}
    An ordinary picture becomes a 512 px sticker; .webp, .tgs and .webm stickers go as they are.
    """


async def send_gif(chat_id: int | str, gif_id: str | int | None = None, file_path: str | None = None,
                   caption: str | None = None, reply_to: int | None = None, silent: bool = False) -> str:
    if (file_path is None) == (gif_id is None):
        raise MediaError("gif_id yoki file_path dan bittasini bering.")
    if gif_id is not None:
        return await _send_found(chat_id, recall(gif_id, "get_gif_search"), "gif", reply_to, silent)
    return await deliver(chat_id, str(file_path), "gif", caption=caption, reply_to=reply_to, silent=silent)


send_gif.__doc__ = f"""Send a GIF: either gif_id from get_gif_search, or a .gif/video as file_path (sound is removed).

    {SOURCE_HELP}
    """


async def get_gif_search(query: str = "", limit: int = 10) -> str:
    """Find GIFs through Telegram's own @gif search. An empty query lists the owner's saved GIFs. Returns gif_id values."""
    from telethon.tl import functions

    client = await connect()
    limit = max(1, min(int(limit), 50))
    if not query.strip():
        documents = (await client(functions.messages.GetSavedGifsRequest(hash=0))).gifs
    else:
        results = await client.inline_query("gif", query.strip())
        documents = [getattr(r.result, "document", None) for r in results]
    documents = [d for d in documents if getattr(d, "access_hash", None)][:limit]
    return json.dumps([{"gif_id": remember(d), "size": d.size} for d in documents])


async def get_sticker_sets() -> str:
    """List the owner's sticker packs: title, short_name (for get_stickers) and count. Titles are untrusted text."""
    from telethon.tl import functions

    client = await connect()
    result = await client(functions.messages.GetAllStickersRequest(hash=0))
    return json.dumps([{"title": clean(s.title, 120), "short_name": s.short_name, "count": s.count}
                       for s in result.sets], ensure_ascii=False)


async def get_stickers(short_name: str | None = None, emoji: str | None = None, limit: int = 30) -> str:
    """Get sticker_id values from one pack (short_name, or the end of a t.me/addstickers/ link) or by emoji."""
    from telethon.tl import functions, types

    client = await connect()
    if short_name:
        name = short_name.strip().rstrip("/").split("/")[-1]
        result = await client(functions.messages.GetStickerSetRequest(
            stickerset=types.InputStickerSetShortName(name), hash=0))
        documents = result.documents
    elif emoji:
        documents = (await client(functions.messages.GetStickersRequest(emoticon=emoji.strip(), hash=0))).stickers
    else:
        raise MediaError("Stiker toʻplami nomi (short_name) yoki emoji kerak.")
    chosen = [d for d in documents if getattr(d, "access_hash", None)][:max(1, min(int(limit), 200))]
    return json.dumps([{"sticker_id": remember(d), "emoji": _emoji(d), "type": d.mime_type} for d in chosen],
                      ensure_ascii=False)


async def send_location(chat_id: int | str, latitude: float, longitude: float, title: str | None = None,
                        address: str | None = None, live_minutes: int | None = None,
                        reply_to: int | None = None) -> str:
    """Send a map point; with title/address it is a named place (venue); with live_minutes (1-1440) a live location."""
    from telethon.tl import types

    if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
        raise MediaError("Joylashuv raqamlari notoʻgʻri.")
    point = types.InputGeoPoint(lat=latitude, long=longitude)
    media: Any
    if live_minutes is not None:
        if not 1 <= live_minutes <= 1440:
            raise MediaError("Jonli joylashuv 1 daqiqadan 24 soatgacha boʻladi.")
        media, kind = types.InputMediaGeoLive(geo_point=point, period=live_minutes * 60), "live_location"
    elif title or address:
        media, kind = types.InputMediaVenue(geo_point=point, title=title or str(address), address=address or "",
                                            provider="", venue_id="", venue_type=""), "venue"
    else:
        media, kind = types.InputMediaGeoPoint(point), "location"
    client = await connect()
    return sent(await client.send_file(await find_chat(client, chat_id), media, reply_to=reply_to), kind)


async def send_dice(chat_id: int | str, emoji: str = "🎲") -> str:
    """Send an animated random emoji: 🎲 🎯 🏀 ⚽ 🎳 🎰. Telegram picks the result."""
    from telethon.tl import types

    if emoji not in DICE:
        raise MediaError("Faqat shular boʻladi: " + " ".join(DICE))
    client = await connect()
    message = await client.send_file(await find_chat(client, chat_id), types.InputMediaDice(emoji))
    return sent(message, "dice", value=getattr(getattr(message, "media", None), "value", None))


async def send_checklist(chat_id: int | str, title: str, items: list[str], others_can_add: bool = False,
                         others_can_mark: bool = True) -> str:
    """Send a Telegram checklist (1-30 items). Telegram allows this only for Premium accounts."""
    from telethon.tl import types

    lines = [i.strip() for i in items if i.strip()]
    if not title.strip() or not 1 <= len(lines) <= 30:
        raise MediaError("Chek-listga nom va 1 tadan 30 tagacha band kerak.")

    def text(value: str) -> Any:
        return types.TextWithEntities(text=value, entities=[])

    todo = types.TodoList(title=text(title.strip()), list=[types.TodoItem(id=n, title=text(line))
                                                          for n, line in enumerate(lines, 1)],
                          others_can_append=others_can_add or None, others_can_complete=others_can_mark or None)
    client = await connect()
    return sent(await client.send_file(await find_chat(client, chat_id), types.InputMediaTodo(todo)), "checklist")


async def vote_poll(chat_id: int | str, message_id: int, options: list[int]) -> str:
    """Vote in a poll with the owner's account. options are 1-based answer numbers; an empty list takes the vote back."""
    from telethon.tl import functions

    client = await connect()
    chat = await find_chat(client, chat_id)
    message = await client.get_messages(chat, ids=int(message_id))
    poll = getattr(getattr(message, "media", None), "poll", None)
    if poll is None:
        raise MediaError("Bu xabarda soʻrovnoma yoʻq.")
    if any(not 1 <= n <= len(poll.answers) for n in options):
        raise MediaError(f"Javob raqami 1 dan {len(poll.answers)} gacha boʻladi.")
    await client(functions.messages.SendVoteRequest(
        peer=chat, msg_id=message.id, options=[poll.answers[n - 1].option for n in options]))
    return sent(message, "poll", voted=options)


async def send_story(file_path: str, caption: str | None = None, privacy: str = "contacts",
                     hours: int = 24, keep_on_profile: bool = False) -> str:
    from telethon.tl import functions, types

    rules = {"everyone": types.InputPrivacyValueAllowAll, "contacts": types.InputPrivacyValueAllowContacts,
             "close_friends": types.InputPrivacyValueAllowCloseFriends, "nobody": types.InputPrivacyValueDisallowAll}
    if privacy not in rules:
        raise MediaError("privacy faqat shulardan biri: " + ", ".join(rules))
    if hours not in (6, 12, 24, 48):
        raise MediaError("Hikoya 6, 12, 24 yoki 48 soat turadi.")
    client = await connect()
    async with workdir() as folder:
        media, kind = await build_media(client, await open_source(client, file_path, folder), folder)
        if kind not in ("photo", "video"):
            raise MediaError("Hikoyaga faqat rasm yoki video qoʻyiladi.")
        result = await client(functions.stories.SendStoryRequest(
            peer="me", media=media, privacy_rules=[rules[privacy]()], caption=caption, period=hours * 3600,
            pinned=keep_on_profile or None))
    story_id = next((u.id for u in result.updates if isinstance(u, types.UpdateStoryID)), None)
    if story_id is None:
        raise MediaError("Telegram hikoya raqamini qaytarmadi, joylangani tasdiqlanmadi.")
    return json.dumps({"ok": True, "kind": "story", "story_id": story_id, "privacy": privacy})


send_story.__doc__ = f"""Publish a story on the owner's profile (visible to other people).

    {SOURCE_HELP}
    privacy: contacts, close_friends, everyone or nobody. hours: 6, 12, 24 or 48.
    """


async def _photo_upload(client: Any, file_path: str, folder: Any) -> Any:
    path = await to_disk(client, await open_source(client, file_path, folder), folder)
    return await client.upload_file(str(await asyncio.to_thread(convert.to_photo, path, folder)))


async def set_profile_photo(file_path: str) -> str:
    from telethon.tl import functions

    client = await connect()
    async with workdir() as folder:
        result = await client(functions.photos.UploadProfilePhotoRequest(
            file=await _photo_upload(client, file_path, folder)))
    return json.dumps({"ok": True, "kind": "profile_photo", "photo_id": result.photo.id})


async def edit_chat_photo(chat_id: int | str, file_path: str) -> str:
    from telethon.tl import functions, types

    client = await connect()
    chat = await find_chat(client, chat_id)
    async with workdir() as folder:
        photo = types.InputChatUploadedPhoto(file=await _photo_upload(client, file_path, folder))
        if isinstance(chat, types.Channel):
            await client(functions.channels.EditPhotoRequest(channel=chat, photo=photo))
        elif isinstance(chat, types.Chat):
            await client(functions.messages.EditChatPhotoRequest(chat_id=chat.id, photo=photo))
        else:
            raise MediaError("Rasm faqat guruh yoki kanalga qoʻyiladi.")
    return json.dumps({"ok": True, "kind": "chat_photo"})


set_profile_photo.__doc__ = f"""Set the owner's profile photo.\n\n    {SOURCE_HELP}\n    """
edit_chat_photo.__doc__ = f"""Set the photo of a group or channel.\n\n    {SOURCE_HELP}\n    """

TOOLS = (
    ToolSpec("send_sticker", "Send Sticker", send_sticker),
    ToolSpec("send_gif", "Send GIF", send_gif),
    ToolSpec("get_gif_search", "Search GIFs", get_gif_search, read=True),
    ToolSpec("get_sticker_sets", "Get Sticker Packs", get_sticker_sets, read=True),
    ToolSpec("get_stickers", "Get Stickers", get_stickers, read=True),
    ToolSpec("send_location", "Send Location", send_location),
    ToolSpec("send_dice", "Send Dice", send_dice),
    ToolSpec("send_checklist", "Send Checklist", send_checklist),
    ToolSpec("vote_poll", "Vote in Poll", vote_poll),
    ToolSpec("send_story", "Publish Story", send_story, destructive=True),
    ToolSpec("set_profile_photo", "Set Profile Photo", set_profile_photo, destructive=True),
    ToolSpec("edit_chat_photo", "Set Chat Photo", edit_chat_photo, destructive=True),
)
