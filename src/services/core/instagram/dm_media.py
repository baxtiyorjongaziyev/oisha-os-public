"""Instagram Directdagi rasm, ovoz, video va fayllarni matnga aylantirish.

Matn mijozdan kelgan ishonchsiz maʼlumot. Rasm va videodagi telefon raqamlari niqoblanadi:
ular begona eʼlonniki boʻlishi mumkin va mijoz raqami sifatida CRMga tushmasligi kerak.
"""
from __future__ import annotations

import asyncio
import re
import time
from collections import defaultdict, deque
from urllib.parse import urljoin, urlsplit

import httpx
import structlog

from src.services.core.business_reply import media as shared

logger = structlog.get_logger("InstagramDMMedia")

PLACEHOLDER = "[ilova]"
KINDS = {
    "image": "rasm", "video": "video", "audio": "ovozli xabar", "file": "fayl", "share": "post",
    "ig_reel": "reel", "reel": "reel", "story_mention": "istoriya",
}
MAX_ITEMS = 3
MAX_CHARS = 1500
LIMIT_PER_HOUR = 15
_HOSTS = ("fbsbx.com", "fbcdn.net", "cdninstagram.com")
_NUMBER = re.compile(r"\+?\d[\d ()-]{7,}\d")
_used: dict[str, deque] = defaultdict(deque)


def attachments(message: dict) -> list[tuple[str, str]]:
    """(tur, havola): faqat tushuniladigan turlar."""
    out = []
    for item in message.get("attachments") or []:
        kind = str((item or {}).get("type") or "") if isinstance(item, dict) else ""
        if kind in KINDS:
            out.append((kind, str((item.get("payload") or {}).get("url") or "")))
    return out[:MAX_ITEMS]


def collect(event: dict) -> list[tuple[str, str]]:
    return attachments(event.get("message") or {})


def _allowed(url: str) -> bool:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    return parts.scheme == "https" and any(host == h or host.endswith("." + h) for h in _HOSTS)


async def download(url: str) -> tuple[bytes, str]:
    """Faqat Meta fayl serverlaridan, har bir yoʻnaltirish ham tekshiriladi."""
    async with httpx.AsyncClient(timeout=20) as client:
        for _ in range(4):
            if not _allowed(url):
                raise ValueError("host")
            async with client.stream("GET", url) as response:
                if response.is_redirect:
                    url = urljoin(url, response.headers.get("location", ""))
                    continue
                response.raise_for_status()
                data = bytearray()
                async for chunk in response.aiter_bytes(65536):
                    if len(data) + len(chunk) > shared.LIMIT:
                        raise ValueError("size")
                    data.extend(chunk)
                mime = response.headers.get("content-type", "").split(";")[0].strip().lower()
                return bytes(data), mime
    raise ValueError("redirects")


async def _understand(data: bytes, mime: str) -> str:
    from src.services.core.instagram.ai_router import get_instagram_router

    # Metaʼga eʼlon qilingan xizmatlar: ovoz faqat Groqʼga boradi.
    return await shared.understand(data, mime, get_instagram_router(), ("groq",))


def _allow(sender_id: str) -> bool:
    now, log = time.time(), _used[sender_id]
    while log and now - log[0] > 3600:
        log.popleft()
    if len(log) >= LIMIT_PER_HOUR:
        return False
    log.append(now)
    return True


async def _describe_one(sender_id: str, kind: str, url: str) -> str:
    label, text = KINDS[kind], ""
    try:
        if url and _allow(sender_id):
            data, mime = await download(url)
            if data and mime.startswith(("image/", "video/", "audio/", "application/pdf")):
                # Instagram ovozli xabari baʼzan video/mp4 turi bilan keladi.
                mime = "audio/mp4" if kind == "audio" and mime == "video/mp4" else mime
                text = " ".join((await _understand(data, mime)).split())
    except Exception as exc:  # noqa: BLE001 - ilova xatosi suhbatni toʻxtatmaydi
        logger.warning("[IG-MEDIA] unavailable", kind=kind, error=type(exc).__name__)
    text = text.replace("[LEAD_DATA", "").replace("[", "(").replace("]", ")")[:MAX_CHARS]
    if not text:
        return f"[Mijoz {label} yubordi, ichini oʻqib boʻlmadi]"
    if kind == "audio":
        return f"[Ovozli xabar matni] {text}"
    return f"[Mijoz {label} yubordi, mazmuni: {_NUMBER.sub('(raqam)', text)}]"


async def enrich(sender_id: str, text: str, media: list[tuple[str, str]]) -> str:
    """Mijoz matniga ilovalar mazmunini qoʻshadi."""
    if not media:
        return text
    described = await asyncio.gather(*(_describe_one(sender_id, k, u) for k, u in media))
    own = "" if text == PLACEHOLDER else text
    return "\n".join(filter(None, (own, *described)))
