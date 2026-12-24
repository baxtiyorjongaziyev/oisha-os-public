"""Reel nutqini bir marta matnga oʻgirib, media_id boʻyicha bazada saqlaydi.

Matn izoh javobiga kontekst boʻladi. STT ishlamasa javob caption bilan davom
etadi va keyinroq qayta uriniladi.
"""
from __future__ import annotations

import asyncio
import re
import subprocess  # nosec B404
import tempfile
import time
from pathlib import Path
from typing import Any, Optional

import requests
import structlog

from src.services.core.instagram.graph_version import graph_base

logger = structlog.get_logger("InstagramReelTranscripts")

_MAX_VIDEO_BYTES = 150 * 1024 * 1024
_RETRY_SEC = 3600
_MIN_WORDS = 8
_MAX_CONTEXT_CHARS = 3500
_retry_at: dict[str, float] = {}


def _key(media_id: str) -> str:
    return f"ig_reel_stt:{media_id}"


def _download(media_id: str, token: str, target: Path) -> Optional[bool]:
    """True: yuklandi. False: bu media video emas. None: vaqtincha xato."""
    try:
        resp = requests.get(
            f"{graph_base()}/{media_id}",
            params={"fields": "media_type,media_url", "access_token": token}, timeout=15,
        )
        if resp.status_code != 200:
            return None
        details = resp.json()
        if str(details.get("media_type") or "").upper() not in {"VIDEO", "REELS"}:
            return False
        if not details.get("media_url"):
            return None
        size = 0
        with requests.get(details["media_url"], timeout=60, stream=True) as video, target.open("wb") as out:
            if video.status_code != 200:
                return None
            for chunk in video.iter_content(1 << 20):
                size += len(chunk)
                if size > _MAX_VIDEO_BYTES:
                    return None
                out.write(chunk)
        return True
    except (requests.RequestException, ValueError) as exc:
        logger.warning("[IG-STT] Video yuklanmadi", media_id=media_id, error=type(exc).__name__)
        return None


def _extract_audio(video: Path) -> bytes:
    result = subprocess.run(  # nosec B603 B607
        ["ffmpeg", "-v", "error", "-i", str(video), "-vn", "-ac", "1", "-ar", "16000",
         "-b:a", "48k", "-f", "mp3", "pipe:1"],
        capture_output=True, timeout=120, check=True,
    )
    return result.stdout


async def _transcribe(media_id: str, token: str) -> Optional[str]:
    """Matn; "" - nutq yoʻq yoki video emas; None - vaqtincha xato."""
    from src.services.call_analytics.helpers import _looks_like_stt_hallucination
    from src.services.core.instagram.ai_router import get_instagram_router

    with tempfile.TemporaryDirectory() as folder:
        video = Path(folder) / "reel.mp4"
        downloaded = await asyncio.to_thread(_download, media_id, token, video)
        if not downloaded:
            return None if downloaded is None else ""
        try:
            audio = await asyncio.to_thread(_extract_audio, video)
        except (OSError, subprocess.SubprocessError) as exc:
            logger.warning("[IG-STT] Audio ajratilmadi", media_id=media_id, error=type(exc).__name__)
            return None
    result = await get_instagram_router().transcribe_audio(audio, "audio/mpeg")
    if result is None:
        return None
    if result.provider == "cloudflare" and "large-v3" not in result.model:
        return None  # til koʻrsatilmagan Whisper oʻzbekchani inglizchaga "tarjima" qiladi
    text = result.text.strip()
    words = re.findall(r"[^\W\d_]{2,}", text)  # musiqali video: «BOOM!», «Hey! Hey!»
    return "" if len(words) < _MIN_WORDS or _looks_like_stt_hallucination(text) else text


async def get_transcript(media_id: str, token: str, db: Any) -> str:
    """Saqlangan matn yoki bir martalik STT. Xatoda boʻsh matn."""
    saved = await db.get_state(_key(media_id))
    if isinstance(saved, dict):
        return str(saved.get("text") or "")
    if time.monotonic() < _retry_at.get(media_id, 0):
        return ""
    try:
        text = await _transcribe(media_id, token)
    except Exception as exc:  # noqa: BLE001 - STT izoh javobini toʻxtatmasin
        logger.warning("[IG-STT] STT xatosi", media_id=media_id, error=type(exc).__name__)
        text = None
    if text is None:
        _retry_at[media_id] = time.monotonic() + _RETRY_SEC
        return ""
    await db.set_state(_key(media_id), {"text": text})
    logger.info("[IG-STT] Reel matni saqlandi", media_id=media_id, chars=len(text))
    return text


async def reel_context(media_id: str, caption: str, token: str, db: Any) -> str:
    """AI uchun: caption (tasdiqlangan faktlar bilan) va reel nutqi."""
    transcript = await get_transcript(media_id, token, db)
    if not transcript:
        return caption
    return f"{caption}\n\nVideodagi nutq (avtomatik yozilgan, xatosi boʻlishi mumkin): {transcript[:_MAX_CONTEXT_CHARS]}".strip()
