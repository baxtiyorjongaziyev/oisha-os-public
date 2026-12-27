"""AI matnini Telegramga toʻgʻri koʻrinadigan qilib yuborish.

LLM promptda "Markdown ishlatma" desak ham baʼzan ``**qalin**``, ``### sarlavha`` yoki
`` `kod` `` yozadi. ``parse_mode=None`` bilan yuborilsa, guruhda yulduzchalar xom holda
koʻrinadi. Bu modul:

- ``to_telegram_html`` — markdown belgilarini Telegram HTML ga aylantiradi
  (``**x**`` -> ``<b>x</b>``), qolgan matnni HTML-escape qiladi;
- ``strip_markdown`` — belgilarni olib tashlaydi (oddiy matn zaxirasi uchun);
- ``reply_formatted`` — avval HTML bilan yuboradi, Telegram rad etsa (BadRequest)
  oʻsha xabarni belgilarsiz oddiy matn qilib yuboradi.

``@user_name`` dagi pastki chiziq va ``2*3`` kabi matn buzilmaydi: faqat juft, chetida
boʻsh joy boʻlmagan belgilar formatlash deb olinadi.
"""
from __future__ import annotations

import html
import logging
import re
from typing import Any, Awaitable, Callable, Optional

logger = logging.getLogger(__name__)

_CODE_RE = re.compile(r"`([^`\n]+)`")
_BOLD_STAR_RE = re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*", re.DOTALL)
_BOLD_UNDER_RE = re.compile(r"(?<![\w@])__(?=\S)(.+?)(?<=\S)__(?!\w)")
_ITALIC_STAR_RE = re.compile(r"(?<![\w*])\*(?=[^\s*])([^*\n]+?)(?<=[^\s*])\*(?![\w*])")
_STRIKE_RE = re.compile(r"~~(?=\S)(.+?)(?<=\S)~~")
_HEADING_RE = re.compile(r"^[ \t]*#{1,6}[ \t]+(.+)$", re.MULTILINE)
_BULLET_RE = re.compile(r"^([ \t]*)[*+][ \t]+", re.MULTILINE)
_HR_RE = re.compile(r"^[ \t]*(?:-{3,}|\*{3,}|_{3,})[ \t]*$", re.MULTILINE)
_BLANK_RUN_RE = re.compile(r"\n{3,}")
# Agentlar baʼzan tayyor Telegram HTML yozadi (<b>, <i>, <a href>). Ular escape qilinmasin,
# aks holda foydalanuvchiga xom "<b>...</b>" koʻrinadi.
_SAFE_TAG_RE = re.compile(
    r"</?(?:b|i|u|s|code|pre|blockquote)>|<a href=\"(?:https?|tg)://[^\"<>\s]+\">|</a>",
    re.IGNORECASE,
)


def _strip_heading_hashes(match: re.Match) -> str:
    heading = match.group(1).rstrip(" \t")
    prefix = heading.rstrip("#")
    if not prefix or prefix.endswith((" ", "\t")):
        return prefix.rstrip(" \t")
    return heading


def _tidy(text: str) -> str:
    text = _HR_RE.sub("", text)
    text = "\n".join(line.rstrip(" \t") for line in text.splitlines())
    return _BLANK_RUN_RE.sub("\n\n", text).strip()


def strip_markdown(text: str) -> str:
    """Markdown belgilarini olib tashlaydi, matnni oʻzgartirmaydi."""
    out = _SAFE_TAG_RE.sub("", text or "")
    out = _CODE_RE.sub(r"\1", out)
    out = _HEADING_RE.sub(_strip_heading_hashes, out)
    out = _BULLET_RE.sub(r"\1• ", out)
    out = _BOLD_STAR_RE.sub(r"\1", out)
    out = _BOLD_UNDER_RE.sub(r"\1", out)
    out = _STRIKE_RE.sub(r"\1", out)
    out = _ITALIC_STAR_RE.sub(r"\1", out)
    return _tidy(out)


def to_telegram_html(text: str) -> str:
    """Markdown -> Telegram HTML (``parse_mode="HTML"`` bilan yuborish uchun)."""
    codes: list[str] = []

    def _stash(match: re.Match) -> str:
        codes.append(match.group(1))
        return f"\x00{len(codes) - 1}\x00"

    tags: list[str] = []

    def _stash_tag(match: re.Match) -> str:
        tags.append(match.group(0))
        return f"\x01{len(tags) - 1}\x01"

    out = _CODE_RE.sub(_stash, text or "")
    out = _SAFE_TAG_RE.sub(_stash_tag, out)
    out = html.escape(out, quote=False)
    out = _HEADING_RE.sub(r"<b>\1</b>", out)
    out = _BULLET_RE.sub(r"\1• ", out)
    out = _BOLD_STAR_RE.sub(r"<b>\1</b>", out)
    out = _BOLD_UNDER_RE.sub(r"<b>\1</b>", out)
    out = _STRIKE_RE.sub(r"<s>\1</s>", out)
    out = _ITALIC_STAR_RE.sub(r"<i>\1</i>", out)
    out = re.sub(
        r"\x00(\d+)\x00",
        lambda m: f"<code>{html.escape(codes[int(m.group(1))], quote=False)}</code>",
        out,
    )
    out = re.sub(r"\x01(\d+)\x01", lambda m: tags[int(m.group(1))], out)
    return _tidy(out)


def _is_bad_request(exc: BaseException) -> bool:
    """Telegram matnni rad etdi (masalan, HTML tegi buzilgan) — bu holatda hech narsa yuborilmagan."""
    name = type(exc).__name__
    return "BadRequest" in name or "can't parse entities" in str(exc).lower()


async def send_formatted(
    send: Callable[..., Awaitable[Any]], text: str, **kwargs: Any
) -> Optional[Any]:
    """``send(text, parse_mode=...)`` — avval HTML, rad etilsa belgilarsiz oddiy matn.

    Tarmoq xatosi kabi boshqa xatolar qayta urinilmaydi (xabar ikki marta chiqmasin).
    """
    if not (text or "").strip():
        return None
    try:
        return await send(to_telegram_html(text), parse_mode="HTML", **kwargs)
    except Exception as exc:  # noqa: BLE001
        if not _is_bad_request(exc):
            raise
        logger.warning("[TG-TEXT] HTML rad etildi, oddiy matnga oʻtildi: %s", exc)
        return await send(strip_markdown(text), parse_mode=None, **kwargs)


async def reply_formatted(message: Any, text: str, **kwargs: Any) -> Optional[Any]:
    return await send_formatted(message.reply, text, **kwargs)


async def answer_formatted(message: Any, text: str, **kwargs: Any) -> Optional[Any]:
    return await send_formatted(message.answer, text, **kwargs)
