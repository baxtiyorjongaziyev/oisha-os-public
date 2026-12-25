"""ffmpeg va Pillow bilan Telegram talab qiladigan koʻrinishga oʻtkazish."""
from __future__ import annotations

import asyncio
import json
import shutil
from dataclasses import dataclass
from pathlib import Path

from .base import MediaError

ROUND_SIZE = 384
ROUND_SECONDS = 60
TIMEOUT = 200
_WAVE_POINTS = 100
# Direct media containers only; playlist/concat demuxers can open other files
# even when network protocols are disabled.
_INPUT_FORMATS = (
    "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,mpeg,mpegts,mp3,flac,wav,ogg,"
    "aac,amr,aiff,asf,flv,m4v,h264,hevc,av1,gif,gif_pipe,apng,jpeg_pipe,png_pipe,"
    "webp_pipe,bmp_pipe,tiff_pipe,image2pipe"
)
_INPUT_RESTRICTIONS = ("-protocol_whitelist", "file,pipe", "-format_whitelist", _INPUT_FORMATS)
_busy = asyncio.Semaphore(2)


@dataclass(frozen=True)
class Probe:
    duration: float = 0.0
    width: int = 0
    height: int = 0
    video: str = ""
    audio: str = ""
    container: str = ""


def _binary(name: str) -> str:
    found = shutil.which(name) or shutil.which(name, path="/usr/bin:/usr/local/bin")
    if not found:
        raise MediaError("Serverda video va ovozni qayta ishlaydigan dastur (ffmpeg) yoʻq.")
    return found


async def _run(binary: str, *args: str, timeout: int = TIMEOUT) -> bytes:
    async with _busy:
        process = await asyncio.create_subprocess_exec(
            _binary(binary), *args, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        try:
            output, _ = await asyncio.wait_for(process.communicate(), timeout)
        except TimeoutError as exc:
            raise MediaError("Faylni qayta ishlash juda choʻzilib ketdi.") from exc
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
    if process.returncode:
        raise MediaError("Fayl buzilgan yoki bu turdagi faylni oʻgirib boʻlmaydi.")
    return output


async def _ffmpeg(source: Path, target: Path, *args: str) -> Path:
    # Faqat mahalliy fayl: pleylist ichidagi havola yoki boshqa yoʻl ochilmaydi.
    await _run("ffmpeg", "-v", "error", "-y", *_INPUT_RESTRICTIONS, "-i", str(source),
               "-map_metadata", "-1", *args, str(target))
    if not target.is_file() or not target.stat().st_size:
        raise MediaError("Faylni kerakli koʻrinishga oʻtkazib boʻlmadi.")
    return target


async def probe(path: Path) -> Probe:
    raw = await _run("ffprobe", "-v", "error", *_INPUT_RESTRICTIONS, "-print_format", "json",
                     "-show_format", "-show_streams", str(path), timeout=30)
    data = json.loads(raw or b"{}")
    streams = data.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"
                  and not (s.get("disposition") or {}).get("attached_pic")), {})
    audio = next((s for s in streams if s.get("codec_type") == "audio"), {})
    form = data.get("format") or {}
    width, height = int(video.get("width") or 0), int(video.get("height") or 0)
    turned = next((abs(int(s["rotation"])) for s in video.get("side_data_list") or [] if "rotation" in s), 0)
    if turned % 180 == 90:
        width, height = height, width
    return Probe(float(form.get("duration") or video.get("duration") or 0), width, height,
                 video.get("codec_name") or "", audio.get("codec_name") or "", form.get("format_name") or "")


async def to_voice(source: Path, folder: Path) -> Path:
    if not (await probe(source)).audio:
        raise MediaError("Bu faylda ovoz yoʻq.")
    return await _ffmpeg(source, folder / "ovoz.ogg", "-vn", "-ac", "1", "-ar", "48000",
                         "-c:a", "libopus", "-b:a", "48k", "-application", "voip")


async def to_music(source: Path, folder: Path) -> Path:
    """Musiqa: tayyor audio oʻzgarmaydi, videodan faqat ovozi olinadi."""
    info = await probe(source)
    if not info.audio:
        raise MediaError("Bu faylda ovoz yoʻq.")
    if not info.video and source.suffix.lower() in {".mp3", ".m4a", ".flac", ".ogg", ".wav", ".aac"}:
        return source
    return await _ffmpeg(source, folder / f"{source.stem[:60]}.m4a", "-vn", "-c:a", "aac", "-b:a", "192k")


async def waveform(path: Path) -> bytes:
    """Ovozli xabardagi toʻlqin rasmi: 100 ta nuqta, 0-31."""
    from telethon.utils import encode_waveform

    raw = await _run("ffmpeg", "-v", "error", *_INPUT_RESTRICTIONS, "-i", str(path), "-ac", "1", "-ar", "4000", "-f", "u8", "pipe:1")
    if not raw:
        return encode_waveform(bytes(_WAVE_POINTS))
    step = max(1, len(raw) // _WAVE_POINTS)
    peaks = [max((abs(b - 128) for b in raw[i * step:(i + 1) * step]), default=0) for i in range(_WAVE_POINTS)]
    top = max(peaks) or 1
    return encode_waveform(bytes(min(31, round(31 * p / top)) for p in peaks))


async def to_round(source: Path, folder: Path, trim: bool = False) -> Path:
    info = await probe(source)
    if not info.video:
        raise MediaError("Aylana video uchun video fayl kerak.")
    if info.duration > ROUND_SECONDS + 0.5 and not trim:
        raise MediaError("Aylana video 60 soniyadan oshmaydi. Boshidagi 60 soniyasini olish uchun trim=true yozing.")
    square = (f"crop='min(iw,ih)':'min(iw,ih)',scale={ROUND_SIZE}:{ROUND_SIZE},setsar=1,format=yuv420p")
    return await _ffmpeg(source, folder / "aylana.mp4", "-t", str(ROUND_SECONDS), "-vf", square,
                         "-c:v", "libx264", "-preset", "veryfast", "-crf", "25", "-c:a", "aac", "-b:a", "64k",
                         "-ac", "1", "-movflags", "+faststart")


async def to_video(source: Path, folder: Path) -> Path:
    info = await probe(source)
    if not info.video:
        raise MediaError("Bu faylda video yoʻq.")
    if info.video == "h264" and "mp4" in info.container and info.audio in ("", "aac", "mp3"):
        return source
    return await _ffmpeg(source, folder / f"{source.stem[:60]}_tg.mp4", "-vf",
                         "scale=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p", "-c:v", "libx264", "-preset", "veryfast",
                         "-crf", "23", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart")


async def to_gif(source: Path, folder: Path) -> Path:
    if not (await probe(source)).video:
        raise MediaError("GIF uchun video yoki .gif fayl kerak.")
    return await _ffmpeg(source, folder / "animatsiya.mp4", "-an", "-vf",
                         "scale=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p", "-c:v", "libx264", "-preset", "veryfast",
                         "-crf", "23", "-movflags", "+faststart")


async def thumbnail(source: Path, folder: Path) -> Path | None:
    try:
        return await _ffmpeg(source, folder / "muqova.jpg", "-frames:v", "1", "-vf",
                             "scale='min(320,iw)':'min(320,ih)':force_original_aspect_ratio=decrease", "-q:v", "4")
    except MediaError:
        return None


async def contact_sheet(source: Path, folder: Path) -> Path:
    """Videodan 4 ta kadr bitta rasmda: agent videoni koʻra olishi uchun."""
    seconds = max((await probe(source)).duration, 0.4)
    return await _ffmpeg(source, folder / "kadrlar.jpg", "-vf",
                         f"fps=4/{seconds:.2f},scale=640:640:force_original_aspect_ratio=decrease,"
                         "pad=640:640:(ow-iw)/2:(oh-ih)/2,tile=2x2",
                         "-frames:v", "1", "-q:v", "4")


def open_image(source: Path):
    from PIL import Image

    try:
        image = Image.open(source)
        image.load()
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise MediaError("Rasm ochilmadi: fayl buzilgan yoki rasm emas.") from exc
    return image


def upright(image):
    from PIL import ImageOps

    return ImageOps.exif_transpose(image)


def to_sticker(source: Path, folder: Path) -> Path:
    """Har qanday rasm -> 512 px shaffof WEBP. Tayyor .webp/.tgs/.webm stikerga tegilmaydi."""
    if source.suffix.lower() in {".tgs", ".webm"}:
        return source
    image = upright(open_image(source)).convert("RGBA")
    scale = 512 / max(image.size)
    image = image.resize((max(1, round(image.width * scale)), max(1, round(image.height * scale))))
    target = folder / "stiker.webp"
    image.save(target, "WEBP", quality=90)
    return target


def to_photo(source: Path, folder: Path, side: int = 2560, limit: int = 9_500_000) -> Path:
    """Telegram rasmi: JPEG, 10 MB gacha, tomonlar nisbati 20 dan oshmaydi."""
    image = open_image(source)
    if max(image.size) > 20 * min(image.size):
        raise MediaError("Rasm juda choʻzinchoq, uni kind=document bilan fayl qilib yuboring.")
    turned = (image.getexif().get(0x0112) or 1) != 1
    if image.format == "JPEG" and not turned and max(image.size) <= side and source.stat().st_size <= limit:
        return source
    image = upright(image)
    if image.mode not in ("RGB", "L"):
        from PIL import Image

        rgba = image.convert("RGBA")
        flat = Image.new("RGB", rgba.size, "white")
        flat.paste(rgba, mask=rgba.getchannel("A"))
        image = flat
    image.thumbnail((side, side))
    target = folder / f"{source.stem[:60]}_tg.jpg"
    image.save(target, "JPEG", quality=92)
    return target
