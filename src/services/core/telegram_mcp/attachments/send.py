"""Fayl yuborish: rasm, video, GIF, ovoz, aylana video, stiker, musiqa, hujjat, albom."""
from __future__ import annotations

import asyncio
import mimetypes
from pathlib import Path
from typing import Any

from . import convert
from .base import MediaError, ToolSpec, connect, find_chat, sent, when
from .sources import MAX_BYTES, Source, open_source, to_disk, workdir

KINDS = ("auto", "photo", "video", "gif", "voice", "video_note", "audio", "sticker", "document")
_PHOTO_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".bmp", ".tif", ".tiff"}
_AUDIO_MIME = {".m4a": "audio/mp4", ".aac": "audio/aac", ".flac": "audio/flac", ".ogg": "audio/ogg", ".wav": "audio/x-wav"}
SOURCE_HELP = """file_path is where the file comes from (not a path on the user's own computer):
      tg:me/123 or a https://t.me/... link = media of an existing Telegram message (best for files the owner
      drops into Saved Messages); drive:<id> or a Google Drive link; a direct https link; data:<mime>;base64,...
      for small files (up to about 40 KB); or a name inside the server media folder (see download_media)."""


def message_kind(message: Any) -> str:
    """Telegramdagi xabar turi."""
    from telethon.tl import types

    for name in ("video_note", "voice", "sticker", "gif", "video", "audio", "photo"):
        if getattr(message, name, None):
            return name
    media = getattr(message, "media", None)
    names = {
        types.MessageMediaPoll: "poll", types.MessageMediaContact: "contact", types.MessageMediaDice: "dice",
        types.MessageMediaGeo: "location", types.MessageMediaGeoLive: "live_location",
        types.MessageMediaVenue: "venue", types.MessageMediaToDo: "checklist", types.MessageMediaStory: "story",
        types.MessageMediaWebPage: "link_preview", types.MessageMediaDocument: "document",
        types.MessageMediaInvoice: "invoice", types.MessageMediaGame: "game",
        types.MessageMediaPaidMedia: "paid_media", types.MessageMediaGiveaway: "giveaway",
    }
    return names.get(type(media), "text" if media is None else "other")


def guess_kind(path: Path) -> str:
    suffix = path.suffix.lower()
    mime = mimetypes.guess_type(path.name)[0] or ""
    if suffix == ".gif":
        return "gif"
    if suffix in _PHOTO_SUFFIXES:
        return "photo"
    if suffix == ".tgs":
        return "sticker"
    if mime.startswith("video/"):
        return "video"
    return "audio" if mime.startswith("audio/") else "document"


async def _document(client: Any, path: Path, mime: str, attributes: list[Any], *, thumb: Path | None = None,
                    spoiler: bool = False, as_file: bool = False, silent_video: bool = False) -> Any:
    from telethon.tl import types

    if path.stat().st_size > MAX_BYTES:
        raise MediaError("Fayl juda katta (500 MB dan oshmasin).")
    return types.InputMediaUploadedDocument(
        file=await client.upload_file(str(path)), mime_type=mime,
        attributes=[*attributes, types.DocumentAttributeFilename(path.name)],
        thumb=await client.upload_file(str(thumb)) if thumb else None,
        spoiler=spoiler or None, force_file=as_file or None, nosound_video=silent_video or None)


async def _video(client: Any, path: Path, folder: Path, kind: str, trim: bool, spoiler: bool) -> Any:
    from telethon.tl import types

    if kind == "video_note":
        path = await convert.to_round(path, folder, trim)
    else:
        path = await (convert.to_gif(path, folder) if kind == "gif" else convert.to_video(path, folder))
    info = await convert.probe(path)
    attributes: list[Any] = [types.DocumentAttributeVideo(
        duration=info.duration, w=info.width, h=info.height, round_message=kind == "video_note" or None,
        supports_streaming=kind == "video" or None, nosound=not info.audio or None)]
    if kind == "gif":
        attributes.append(types.DocumentAttributeAnimated())
    return await _document(client, path, "video/mp4", attributes, thumb=await convert.thumbnail(path, folder),
                           spoiler=spoiler, silent_video=kind == "video")


async def _audio(client: Any, path: Path, folder: Path, kind: str) -> Any:
    from telethon.tl import types

    if kind == "voice":
        path = await convert.to_voice(path, folder)
        info = await convert.probe(path)
        attribute = types.DocumentAttributeAudio(
            duration=max(1, round(info.duration)), voice=True, waveform=await convert.waveform(path))
        return await _document(client, path, "audio/ogg", [attribute])
    path = await convert.to_music(path, folder)
    info = await convert.probe(path)
    attribute = types.DocumentAttributeAudio(duration=max(1, round(info.duration)), title=path.stem[:64])
    return await _document(client, path, _AUDIO_MIME.get(path.suffix.lower(), "audio/mpeg"), [attribute])


async def _sticker(client: Any, path: Path, folder: Path, emoji: str) -> Any:
    from telethon.tl import types

    path = await asyncio.to_thread(convert.to_sticker, path, folder)
    mime = {".tgs": "application/x-tgsticker", ".webm": "video/webm"}.get(path.suffix.lower(), "image/webp")
    attributes: list[Any] = [types.DocumentAttributeSticker(alt=emoji, stickerset=types.InputStickerSetEmpty())]
    if mime == "image/webp":
        from PIL import Image

        with Image.open(path) as image:
            attributes.append(types.DocumentAttributeImageSize(*image.size))
    return await _document(client, path, mime, attributes)


async def build_media(client: Any, source: Source, folder: Path, kind: str = "auto", *, trim: bool = False,
                      spoiler: bool = False, emoji: str = "🙂") -> tuple[Any, str]:
    """(Telegramga tayyor media, turi). Telegramdagi xabar turi mos boʻlsa qayta yuklanmaydi."""
    from telethon.tl import types
    from telethon.utils import get_input_media

    if kind not in KINDS:
        raise MediaError("kind faqat shulardan biri: " + ", ".join(KINDS))
    if source.message is not None:
        now = message_kind(source.message)
        if kind in ("auto", now):
            try:
                media = get_input_media(source.message.media)
            except TypeError as exc:
                raise MediaError("Bu turdagi xabarni qayta yuborib boʻlmaydi, forward qiling.") from exc
            if spoiler and hasattr(media, "spoiler"):
                media.spoiler = True
            return media, now
    path = await to_disk(client, source, folder)
    kind = guess_kind(path) if kind == "auto" else kind
    if kind == "photo":
        path = await asyncio.to_thread(convert.to_photo, path, folder)
        return types.InputMediaUploadedPhoto(await client.upload_file(str(path)), spoiler=spoiler or None), kind
    if kind in ("video", "gif", "video_note"):
        return await _video(client, path, folder, kind, trim, spoiler), kind
    if kind in ("voice", "audio"):
        return await _audio(client, path, folder, kind), kind
    if kind == "sticker":
        return await _sticker(client, path, folder, emoji), kind
    mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return await _document(client, path, mime, [], as_file=True), "document"


async def deliver(chat_id: int | str, file_path: str, kind: str, *, caption: str | None = None,
                  parse_mode: str | None = None, reply_to: int | None = None, silent: bool = False,
                  spoiler: bool = False, schedule_date: str | None = None, trim: bool = False,
                  emoji: str = "🙂") -> str:
    moment = when(schedule_date)
    client = await connect()
    chat = await find_chat(client, chat_id)
    async with workdir() as folder:
        source = await open_source(client, file_path, folder)
        media, real = await build_media(client, source, folder, kind, trim=trim, spoiler=spoiler, emoji=emoji)
        message = await client.send_file(
            chat, media, caption=caption, parse_mode=parse_mode, reply_to=reply_to, silent=silent or None,
            schedule=moment)
    return sent(message, real, **({"scheduled": moment.isoformat()} if moment else {}))


async def send_file(chat_id: int | str, file_path: str | list[str], caption: str | None = None,
                    kind: str = "auto", parse_mode: str | None = None, reply_to: int | None = None,
                    silent: bool = False, spoiler: bool = False, schedule_date: str | None = None,
                    trim: bool = False) -> str:
    if isinstance(file_path, list):
        return await send_album(chat_id, file_path, caption, parse_mode, reply_to, silent, schedule_date)
    return await deliver(chat_id, file_path, kind, caption=caption, parse_mode=parse_mode, reply_to=reply_to,
                         silent=silent, spoiler=spoiler, schedule_date=schedule_date, trim=trim)


send_file.__doc__ = f"""Send any one file: photo, video, GIF, voice, round video, music, sticker or document.

    {SOURCE_HELP}
    kind: auto (by file type), photo, video, gif, voice, video_note (round video), audio (music), sticker,
      document (unchanged original file). Conversion to what Telegram needs is automatic.
    parse_mode: html or md for the caption. reply_to: message id to answer (or topic id in a forum).
    spoiler hides a photo/video until tapped. trim cuts a long video_note to 60 s.
    schedule_date: ISO time, Tashkent if no zone. chat_id "me" is Saved Messages. A list of 2-10 is an album.
    """


async def send_album(chat_id: int | str, file_paths: list[str], caption: str | None = None,
                     parse_mode: str | None = None, reply_to: int | None = None, silent: bool = False,
                     schedule_date: str | None = None) -> str:
    if not 2 <= len(file_paths) <= 10:
        raise MediaError("Albomda 2 tadan 10 tagacha fayl boʻladi.")
    moment = when(schedule_date)
    client = await connect()
    chat = await find_chat(client, chat_id)
    async with workdir() as folder:
        items, kinds = [], []
        for number, raw in enumerate(file_paths):
            place = folder / str(number)
            place.mkdir()
            media, kind = await build_media(client, await open_source(client, raw, place), place)
            items.append(media)
            kinds.append(kind)
        groups = {"visual" if k in ("photo", "video") else k for k in kinds}
        if len(groups) != 1 or not groups <= {"visual", "document", "audio"}:
            raise MediaError("Albomga faqat rasm va videolar, yoki faqat hujjatlar, yoki faqat musiqa yigʻiladi.")
        messages = await client.send_file(chat, items, caption=caption, parse_mode=parse_mode, reply_to=reply_to,
                                          silent=silent or None, schedule=moment)
    return sent(messages, "album", kinds=kinds)


send_album.__doc__ = f"""Send 2-10 photos/videos (or only documents, or only music) as one Telegram album.

    Each item of file_paths is a source: {SOURCE_HELP}
    """


async def send_voice(chat_id: int | str, file_path: str, caption: str | None = None, reply_to: int | None = None,
                     silent: bool = False, schedule_date: str | None = None) -> str:
    return await deliver(chat_id, file_path, "voice", caption=caption, reply_to=reply_to, silent=silent,
                         schedule_date=schedule_date)


send_voice.__doc__ = f"""Send a voice message. Any audio or video with sound is converted automatically.

    {SOURCE_HELP}
    """


async def send_video_note(chat_id: int | str, file_path: str, reply_to: int | None = None, silent: bool = False,
                          schedule_date: str | None = None, trim: bool = False) -> str:
    return await deliver(chat_id, file_path, "video_note", reply_to=reply_to, silent=silent,
                         schedule_date=schedule_date, trim=trim)


send_video_note.__doc__ = f"""Send a round video message (aylana video). Any video is cropped to a circle, max 60 s.

    {SOURCE_HELP}
    trim=true keeps the first 60 seconds of a longer video.
    """


async def edit_message_media(chat_id: int | str, message_id: int, file_path: str, caption: str | None = None,
                             kind: str = "auto") -> str:
    from telethon.tl import functions

    client = await connect()
    chat = await find_chat(client, chat_id)
    old = await client.get_messages(chat, ids=int(message_id))
    if old is None:
        raise MediaError("Almashtiriladigan xabar topilmadi.")
    text, entities = (old.message, old.entities) if caption is None else (caption, None)
    async with workdir() as folder:
        media, real = await build_media(client, await open_source(client, file_path, folder), folder, kind)
        if real not in ("photo", "video", "gif", "audio", "document"):
            raise MediaError("Xabardagi faylni faqat rasm, video, GIF, musiqa yoki hujjatga almashtirsa boʻladi.")
        await client(functions.messages.EditMessageRequest(
            peer=chat, id=int(message_id), media=media, message=text or "", entities=entities))
    return sent(old, real, edited=True)


edit_message_media.__doc__ = f"""Replace the photo/video/file inside an already sent message of the owner.

    {SOURCE_HELP}
    Without caption the old text stays.
    """

TOOLS = (
    ToolSpec("send_file", "Send File", send_file),
    ToolSpec("send_album", "Send Album", send_album),
    ToolSpec("send_voice", "Send Voice", send_voice),
    ToolSpec("send_video_note", "Send Round Video", send_video_note),
    ToolSpec("edit_message_media", "Replace Message Media", edit_message_media, destructive=True),
)
