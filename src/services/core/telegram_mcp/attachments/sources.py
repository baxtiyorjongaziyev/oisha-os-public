"""Fayl qayerdan olinadi: Telegramdagi xabar, Google Drive, https havola, matn (data:) yoki server papkasi.

Server fayllari faqat ``data/telegram_media`` ichidan oʻqiladi: ``.env``, baza va
sessiya fayllari bu yoʻl bilan chiqib keta olmaydi. Havola faqat ochiq internet
manzillaridan yuklanadi (ichki tarmoq, localhost va bulut metadata manzili yopiq).
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import mimetypes
import os
import re
import shutil
import socket
import tempfile
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from email.message import Message
from pathlib import Path
from typing import Any, AsyncIterator
from urllib.parse import unquote, urljoin, urlsplit

from .base import MediaError, find_chat

MAX_BYTES = 500 * 1024 * 1024
MAX_INLINE_BYTES = 32 * 1024 * 1024
KEEP_SECONDS = 3 * 24 * 3600
DRIVE_MANAGED_MARKER = Path("/etc/oisha-media-drive-managed")
MAX_REDIRECTS = 5
_TG_REF = re.compile(r"^tg:(?P<chat>[^/\s]+)/(?P<msg>\d+)$")
_TG_LINK = re.compile(
    r"^https://t\.me/(?:c/(?P<private>\d+)|(?P<name>[A-Za-z0-9_]{4,}))/(?:\d+/)?(?P<msg>\d+)(?:\?.*)?$")
_DRIVE_LINK = re.compile(r"^https://(?:drive|docs)\.google\.com/.*?(?:/d/|[?&]id=)(?P<id>[A-Za-z0-9_-]{10,})")
_DRIVE_REF = re.compile(r"^drive:(?P<id>[A-Za-z0-9_-]{10,})$")


@dataclass
class Source:
    """Yuborishga tayyor narsa: ``path`` — serverdagi nusxa, ``message`` — Telegramdagi asl xabar."""
    name: str
    path: Path | None = None
    message: Any = None


def media_root() -> Path:
    root = Path(os.getenv("TELEGRAM_MCP_MEDIA_DIR") or "data/telegram_media").resolve()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    return root


def _archive_managed() -> bool:
    """Only a confirmed missing marker permits age-only cleanup."""
    try:
        DRIVE_MANAGED_MARKER.lstat()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return True


def prune() -> None:
    """Eski nusxalar serverda qolib ketmasin."""
    if _archive_managed():
        return  # The host archive job verifies its Drive copy before removing any originals.
    border = time.time() - KEEP_SECONDS
    for item in media_root().rglob("*"):
        try:
            if item.is_file() and not item.is_symlink() and item.stat().st_mtime < border:
                if _archive_managed():
                    return
                item.unlink()
        except OSError:
            continue


@asynccontextmanager
async def workdir() -> AsyncIterator[Path]:
    folder = Path(tempfile.mkdtemp(prefix="job_", dir=media_root()))
    try:
        yield folder
    finally:
        await asyncio.to_thread(shutil.rmtree, folder, True)


def safe_name(name: str | None, fallback: str = "fayl") -> str:
    leaf = re.sub(r"[\x00-\x1f\x7f/\\:]", "_", (name or "").replace("\\", "/").split("/")[-1]).strip(". ")
    return leaf[-120:] or fallback


def local_file(raw: str) -> Path:
    root = media_root()
    candidate = Path(raw.strip())
    try:
        path = (candidate if candidate.is_absolute() else root / candidate).resolve(strict=True)
    except OSError as exc:
        raise MediaError(
            "Bunday fayl serverda yoʻq. Fayl manbasi: tg:me/123 (Telegramdagi xabar), "
            "drive:ID, https havola yoki data:...;base64 boʻlishi kerak.") from exc
    if root not in path.parents or not path.is_file():
        raise MediaError("Bu fayl ruxsat berilgan media papkasidan tashqarida.")
    return path


def protected(message: Any, chat: Any = None) -> bool:
    media = getattr(message, "media", None)
    return bool(getattr(message, "noforwards", False) or getattr(chat, "noforwards", False)
                or getattr(media, "ttl_seconds", None))


async def telegram_message(client: Any, chat_id: int | str, message_id: int) -> Any:
    chat = await find_chat(client, chat_id)
    message = await client.get_messages(chat, ids=int(message_id))
    if message is None or getattr(message, "media", None) is None:
        raise MediaError("Bu xabarda fayl yoki media yoʻq.")
    if protected(message, chat):
        raise MediaError("Bu media himoyalangan yoki bir marta koʻriladigan, uni olib boʻlmaydi.")
    return message


async def open_source(client: Any, raw: str, folder: Path) -> Source:
    text = (raw or "").strip()
    if not text:
        raise MediaError("Fayl manbasi koʻrsatilmagan.")
    if match := _TG_REF.match(text):
        message = await telegram_message(client, match["chat"], int(match["msg"]))
        return Source(name=message_name(message), message=message)
    if match := _TG_LINK.match(text):
        chat: int | str = int(f"-100{match['private']}") if match["private"] else match["name"]
        message = await telegram_message(client, chat, int(match["msg"]))
        return Source(name=message_name(message), message=message)
    if match := (_DRIVE_REF.match(text) or _DRIVE_LINK.match(text)):
        return await asyncio.to_thread(_from_drive, match["id"], folder)
    if text.lower().startswith("https://"):
        return await _from_url(text, folder)
    if text.startswith("data:"):
        return _from_data(text, folder)
    if re.match(r"^[a-z][a-z0-9+.-]*:", text, re.I):
        raise MediaError("Faqat https havola qabul qilinadi.")
    path = local_file(text)
    return Source(name=path.name, path=path)


def message_name(message: Any) -> str:
    file = getattr(message, "file", None)
    name = getattr(file, "name", None)
    return safe_name(name, f"telegram_{getattr(message, 'id', 0)}{getattr(file, 'ext', None) or ''}")


async def to_disk(client: Any, source: Source, folder: Path) -> Path:
    """Telegramdagi manbani ham diskka tushiradi (qayta ishlash kerak boʻlganda)."""
    if source.path is not None:
        return source.path
    size = int(getattr(getattr(source.message, "file", None), "size", None) or 0)
    if size > MAX_BYTES:
        raise MediaError("Fayl juda katta (500 MB dan oshmasin).")
    target = folder / safe_name(source.name)
    saved = await client.download_media(source.message, file=str(target))
    if not saved or not Path(saved).is_file():
        raise MediaError("Telegramdan faylni yuklab boʻlmadi.")
    source.path = Path(saved)
    return source.path


def _from_data(text: str, folder: Path) -> Source:
    head, _, body = text.partition(",")
    if not head.endswith(";base64"):
        raise MediaError("data: manbasi base64 koʻrinishida boʻlishi kerak.")
    # Inline base64 must be bounded before allocating a decoded copy. Larger files
    # can be supplied by Telegram or a supported file reference instead.
    if len(body) > 4 * ((MAX_INLINE_BYTES + 2) // 3):
        raise MediaError("Inline fayl juda katta (32 MB dan oshmasin).")
    fields = head[len("data:"):].split(";")
    name = next((unquote(f[5:]) for f in fields if f.startswith("name=")), None)
    suffix = mimetypes.guess_extension(fields[0] or "text/plain") or ".bin"
    try:
        content = base64.b64decode(body, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise MediaError("Fayl matni buzilgan (base64 emas).") from exc
    if len(content) > MAX_INLINE_BYTES:
        raise MediaError("Inline fayl juda katta (32 MB dan oshmasin).")
    if not content:
        raise MediaError("Fayl boʻsh.")
    path = folder / safe_name(name, f"fayl{suffix}")
    path.write_bytes(content)
    return Source(name=path.name, path=path)


def _from_drive(file_id: str, folder: Path) -> Source:
    from src.services.core.gdrive import GoogleDriveSync
    from src.settings import settings

    try:
        drive = GoogleDriveSync(settings.GSHEET_CREDS_FILE)
        meta = drive.service.files().get(
            fileId=file_id, fields="name,size,mimeType", supportsAllDrives=True).execute()
    except Exception as exc:
        raise MediaError(
            "Google Drive fayli ochilmadi: Oishaning Google hisobi bu faylni koʻrmayapti yoki ulanmagan.") from exc
    if str(meta.get("mimeType", "")).startswith("application/vnd.google-apps"):
        raise MediaError("Bu Google hujjati, fayl emas. Avval uni PDF qilib saqlang.")
    if int(meta.get("size") or 0) > MAX_BYTES:
        raise MediaError("Fayl juda katta (500 MB dan oshmasin).")
    path = folder / safe_name(meta.get("name"))
    if not drive.download_file(file_id, str(path)) or not path.stat().st_size:
        raise MediaError("Google Drive faylini yuklab boʻlmadi.")
    return Source(name=path.name, path=path)


def _require_public(raw_ip: str) -> None:
    from src.services.core.crm.tg_amo_bridge.outbound_media import _assert_public_ip

    try:
        _assert_public_ip(raw_ip.split("%", 1)[0])
    except ValueError as exc:
        raise MediaError("Havola ichki manzilga olib boradi, yuklanmaydi.") from exc


def _check_peer(reply: Any) -> None:
    """Ulangan manzilning oʻzi ham ochiq internetda boʻlsin (DNS javobi oʻzgarib qolishi mumkin)."""
    stream = reply.extensions.get("network_stream")
    peer = stream.get_extra_info("server_addr") if stream is not None else None
    if not peer:
        raise MediaError("Havoladagi saytning manzili tekshirilmadi, yuklanmaydi.")
    _require_public(str(peer[0]))


def _public_address(host: str) -> None:
    try:
        found = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise MediaError("Havoladagi sayt topilmadi.") from exc
    for info in found:
        _require_public(str(info[4][0]))


async def _check_url(url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        raise MediaError("Faqat oddiy https havola qabul qilinadi.")
    if parts.port not in (None, 443):
        raise MediaError("Havoladagi port ruxsat etilmagan.")
    await asyncio.to_thread(_public_address, parts.hostname)
    return url


def _response_name(headers: Any, url: str) -> str:
    meta = Message()
    meta["content-disposition"] = headers.get("content-disposition") or ""
    name = safe_name(meta.get_filename() or unquote(urlsplit(url).path), "fayl")
    if "." not in name:
        kind = (headers.get("content-type") or "").split(";")[0].strip()
        name += mimetypes.guess_extension(kind) or ""
    return name


async def _from_url(url: str, folder: Path) -> Source:
    import httpx

    current = await _check_url(url)
    async with httpx.AsyncClient(timeout=60, follow_redirects=False, trust_env=False) as http:
        for _ in range(MAX_REDIRECTS + 1):
            async with http.stream("GET", current, headers={"user-agent": "Mozilla/5.0"}) as reply:
                _check_peer(reply)
                if reply.is_redirect:
                    current = await _check_url(urljoin(current, reply.headers.get("location", "")))
                    continue
                if reply.status_code != 200:
                    raise MediaError(f"Havoladan fayl olinmadi (sayt javobi {reply.status_code}).")
                if (reply.headers.get("content-type") or "").startswith("text/html"):
                    raise MediaError("Havola faylga emas, veb-sahifaga olib boradi.")
                path = folder / _response_name(reply.headers, current)
                await _write_stream(reply, path)
                return Source(name=path.name, path=path)
    raise MediaError("Havola juda koʻp marta boshqa manzilga yoʻnaltirdi.")


async def _write_stream(reply: Any, path: Path) -> None:
    total = 0
    out = await asyncio.to_thread(path.open, "wb")
    try:
        async for chunk in reply.aiter_bytes(1 << 20):
            total += len(chunk)
            if total > MAX_BYTES:
                raise MediaError("Fayl juda katta (500 MB dan oshmasin).")
            await asyncio.to_thread(out.write, chunk)
    finally:
        await asyncio.to_thread(out.close)
    if not total:
        raise MediaError("Havoladagi fayl boʻsh.")
