"""Synthetic Telegram and Office fixtures only."""
import io
import zipfile
from unittest.mock import AsyncMock

import pytest

from src.services.core.business_reply import media, filters


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,mime", [
    ("photo", "image/jpeg"), ("voice", "audio/ogg"), ("audio", "audio/mpeg"),
    ("video_note", "video/mp4"), ("video", "video/mp4"), ("document", "application/pdf"),
])
async def test_captionless_attachment(monkeypatch, kind, mime):
    from src.services.api_server import webhooks
    from src.services.core import business_reply

    item = {"file_id": "synthetic"}
    msg = {"chat": {"id": 91}, "business_connection_id": "test", "from": {"id": 91},
           kind: [item] if kind == "photo" else item}
    receive = AsyncMock(return_value={"handled": True})
    monkeypatch.setattr(business_reply, "handle_business_message", receive)
    monkeypatch.setattr(webhooks, "_business_message_skip_reason", lambda m: "")
    await webhooks.process_telegram_ai_update({"business_message": msg})
    receive.assert_awaited_once_with(msg)
    assert not filters.skip_reason(msg)
    path = "file.pdf" if kind == "document" else "file.mp3"
    monkeypatch.setattr(media, "download", AsyncMock(return_value=(b"fixture", path)))
    model = AsyncMock(return_value="synthetic brief")
    monkeypatch.setattr(media, "gemini", model)
    assert await media.read(msg, None) == "synthetic brief"
    assert model.await_args.args[0][0]["inlineData"]["mimeType"] == mime


@pytest.mark.asyncio
async def test_over_limit():
    bot = AsyncMock()
    assert not await media.read({"voice": {"file_size": media.LIMIT + 1}}, bot)
    bot.call.assert_not_called()


@pytest.mark.parametrize("path,ext,xml", [
    ("word/document.xml", "docx", "<p><t>sample</t></p>"),
    ("ppt/slides/slide1.xml", "pptx", "<p><t>sample</t></p>"),
    ("xl/worksheets/sheet1.xml", "xlsx", '<row><c r="A1" t="s"><v>0</v></c></row>'),
])
def test_office(path, ext, xml):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as z:
        z.writestr(path, '<root xmlns="urn:test">' + xml + "</root>")
        z.writestr("xl/sharedStrings.xml", "<sst><si><t>sample</t></si></sst>")
    assert "sample" in media.extract(data.getvalue(), ext)
