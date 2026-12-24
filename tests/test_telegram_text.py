"""AI matni Telegramda yulduzchasiz koʻrinishi: HTML ga aylantirish va oddiy matn zaxirasi."""
from __future__ import annotations

import pytest

from src.utils.telegram_text import send_formatted, strip_markdown, to_telegram_html

# 2026-12-11 dagi haqiqiy holat: Oisha guruhga shu koʻrinishda yozgan va ** xom chiqqan.
REAL = (
    "1. **Ilhom aka loyihasining patent jarayoni** – patent qolgan.\n"
    "3. **Mas’ul shaxslar**:\n"
    "   - **Kappanboy (loyiha menejeri)** – hujjatlar."
)


def test_bold_becomes_html_and_text_is_escaped():
    out = to_telegram_html(REAL)
    assert "**" not in out
    assert "<b>Ilhom aka loyihasining patent jarayoni</b>" in out
    assert "<b>Kappanboy (loyiha menejeri)</b>" in out
    assert to_telegram_html("5 < 7 & **ok**") == "5 &lt; 7 &amp; <b>ok</b>"


def test_headings_bullets_code_and_italic():
    out = to_telegram_html("### Reja\n* birinchi\n`kod <x>` va *muhim*")
    assert out == "<b>Reja</b>\n• birinchi\n<code>kod &lt;x&gt;</code> va <i>muhim</i>"


def test_usernames_and_math_are_not_touched():
    text = "@kappan_kappayo va @epsigul__fin, 2*3=6, snake_case_name"
    assert to_telegram_html(text) == text
    assert strip_markdown(text) == text


def test_strip_markdown_removes_markers():
    out = strip_markdown(REAL + "\n\n---\n## Xulosa")
    assert "**" not in out and "#" not in out and "---" not in out
    assert "Ilhom aka loyihasining patent jarayoni" in out
    assert out.endswith("Xulosa")


class TelegramBadRequest(Exception):
    pass


async def test_send_formatted_uses_html_then_plain_fallback():
    sent: list[tuple] = []

    async def ok(text, **kwargs):
        sent.append((text, kwargs.get("parse_mode")))

    await send_formatted(ok, "**Salom**")
    assert sent == [("<b>Salom</b>", "HTML")]

    sent.clear()

    async def rejects_html(text, **kwargs):
        if kwargs.get("parse_mode") == "HTML":
            raise TelegramBadRequest("can't parse entities")
        sent.append((text, kwargs.get("parse_mode")))

    await send_formatted(rejects_html, "**Salom**")
    assert sent == [("Salom", None)]


async def test_send_formatted_does_not_resend_on_network_error():
    calls: list = []

    async def flaky(text, **kwargs):
        calls.append(text)
        raise TimeoutError("network")

    with pytest.raises(TimeoutError):
        await send_formatted(flaky, "**Salom**")
    assert len(calls) == 1  # xabar ikki marta chiqib ketmasin


async def test_send_formatted_skips_empty_text():
    async def boom(text, **kwargs):  # pragma: no cover - chaqirilmasligi kerak
        raise AssertionError("yuborilmasligi kerak")

    assert await send_formatted(boom, "  ") is None
