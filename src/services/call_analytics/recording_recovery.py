"""Resolve one missing CRM recording against the same Moizvonki tenant."""
from __future__ import annotations

import logging
import os
import re
import time

import requests

from .moizvonki_calls import fetch_calls

logger = logging.getLogger(__name__)
_TENANT = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.moizvonki\.ru")
_RECORDING = re.compile(r"/calls/recordings/[a-zA-Z0-9._~=/+-]+")
_POSITIVE = re.compile(r"[1-9][0-9]{0,19}")
_MAX_AUDIO_MB = 19


def _trusted_link(url: object, host: str) -> bool:
    if not isinstance(url, str) or not url.startswith(f"https://{host}/"):
        return False
    path = url.removeprefix(f"https://{host}")
    if not _RECORDING.fullmatch(path):
        return False
    return all(part not in {"", ".", ".."} for part in path[1:].removesuffix("/").split("/"))


def _replacement(note: dict, original: str, host: str) -> str | None:
    if note.get("note_type") not in ("call_in", "call_out"):
        return None
    params = note.get("params")
    if not isinstance(params, dict) or params.get("source") != "moizvonkiru" or params.get("link") != original:
        return None
    unique, duration, stamp = str(params.get("uniq")), str(params.get("duration")), str(note.get("created_at"))
    if not all(_POSITIVE.fullmatch(value) for value in (unique, duration, stamp)):
        return None
    email, key = os.getenv("MOIZVONKI_EMAIL"), os.getenv("MOIZVONKI_API_KEY")
    if not email or not key:
        return None
    rows = fetch_calls(
        email, key, int(stamp) - 60, int(stamp) + 60, host,
        deadline=time.monotonic() + 8, single_page=True,
    )
    matches = [row for row in rows if isinstance(row, dict) and str(row.get("db_call_id")) == unique]
    if len(matches) != 1:
        return None
    row = matches[0]
    if (str(row.get("start_time")) != stamp or str(row.get("duration")) != duration
            or str(row.get("answered")).lower() not in {"1", "true"}):
        return None
    candidate = row.get("recording")
    return candidate if candidate != original and _trusted_link(candidate, host) else None


def _mpeg_frame(data: bytes, offset: int) -> int:
    header = data[offset:offset + 4]
    if len(header) != 4 or header[0] != 255 or header[1] & 0xE6 != 0xE2:
        return 0
    version = header[1] >> 3 & 3
    rate, index = header[2] >> 2 & 3, header[2] >> 4
    if version == 1 or rate == 3 or not 1 <= index <= 14:
        return 0
    hz = (44100, 48000, 32000)[rate] // (1 if version == 3 else 2 if version == 2 else 4)
    if version == 3:
        kbps = (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320)[index]
    else:
        kbps = (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160)[index]
    length = (144000 if version == 3 else 72000) * kbps // hz + (header[2] >> 1 & 1)
    return length if offset + length <= len(data) else 0


def _audio_mime(data: bytes) -> str | None:
    if len(data) < 64 or len(data) == 60027:
        return None
    if data.startswith(b"RIFF") and data[8:16] == b"WAVEfmt " and b"data" in data[36:1024]:
        return "audio/wav"
    if data.startswith(b"OggS\x00") and data[28:].startswith((b"OpusHead", b"\x01vorbis")):
        return "audio/ogg"
    if data.startswith(b"fLaC") and data[4] & 127 == 0 and data[5:8] == b"\x00\x00\x22":
        return "audio/flac"
    if data.startswith(b"#!AMR\n") and data[6] & 0x83 == 0:
        return "audio/amr"
    # An ID3 tag alone is not audio. Require two contiguous Layer III frames.
    offset = 0
    if data.startswith(b"ID3"):
        if data[3] not in (2, 3, 4) or max(data[6:10]) > 127:
            return None
        offset = 10 + sum(value << shift for value, shift in zip(data[6:10], (21, 14, 7, 0)))
    first = _mpeg_frame(data, offset)
    if first and _mpeg_frame(data, offset + first):
        return "audio/mpeg"
    return None


def _download(url: str, limit: int, session) -> tuple[bytes, str] | None:
    # Avoid the login session's status retries. Never follow a replacement redirect.
    with requests.get(
        url, cookies=getattr(session, "cookies", None), headers={"Accept-Encoding": "identity"},
        allow_redirects=False, timeout=(5, 10), stream=True,
    ) as resp:
        if resp.status_code != 200 or resp.history or resp.url != url:
            return None
        mime = resp.headers.get("Content-Type", "").partition(";")[0].strip().lower()
        if not mime.startswith("audio/") and mime != "application/octet-stream":
            return None
        if resp.headers.get("Content-Encoding", "identity").lower() != "identity":
            return None
        size = resp.headers.get("Content-Length")
        if size is not None and (not size.isdecimal() or not 0 < int(size) <= limit):
            return None
        data = bytearray()
        for chunk in resp.iter_content(chunk_size=65536):
            if len(data) + len(chunk) > limit:
                return None
            data.extend(chunk)
        if size is not None and len(data) != int(size):
            return None
        audio = bytes(data)
        detected = _audio_mime(audio)
        return (audio, detected) if detected else None


def recover_recording(note: dict, original: str, settings, max_audio_mb: int, session) -> tuple[bytes, str] | None:
    """After a direct 404, permit one calls.list request and one verified audio GET."""
    try:
        domain = getattr(settings, "MOIZVONKI_DOMAIN", None) or os.getenv("MOIZVONKI_DOMAIN", "")
        host = domain.strip().lower().removeprefix("https://").rstrip("/")
        if not _TENANT.fullmatch(host) or not _trusted_link(original, host) or max_audio_mb <= 0:
            return None
        replacement = _replacement(note, original, host)
        if replacement:
            return _download(replacement, min(max_audio_mb, _MAX_AUDIO_MB) * 1024 * 1024, session)
    except (requests.RequestException, TimeoutError, RuntimeError, ValueError, AttributeError, TypeError) as exc:
        logger.warning("[CALL] Recording lookup unavailable (%s)", type(exc).__name__)
    return None
