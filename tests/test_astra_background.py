"""Synthetic inputs only. No Telegram, credentials or live model calls."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.services.utils import astra_background as astra


@pytest.mark.asyncio
async def test_astra_opt_in(monkeypatch):
    monkeypatch.delenv("OISHA_ASTRA_BACKGROUND", raising=False)
    run = AsyncMock(return_value="63")
    monkeypatch.setattr(astra, "run", run)
    assert await astra.generate("37+26") is None
    run.assert_not_called()
    monkeypatch.setenv("OISHA_ASTRA_BACKGROUND", "1")
    result = await astra.generate("37+26", {"system_instruction": "sum"})
    assert result.text == "63"
    run.assert_awaited_once_with("sum\n37+26", [])


@pytest.mark.asyncio
async def test_transcription_stays_on_existing_provider(monkeypatch, caplog):
    monkeypatch.setenv("OISHA_ASTRA_BACKGROUND", "1")
    run = AsyncMock()
    monkeypatch.setattr(astra, "run", run)
    audio = SimpleNamespace(inline_data=SimpleNamespace(mime_type="audio/ogg", data=b"synthetic"))
    assert await astra.generate(["transcribe", audio]) is None
    assert "Astra unavailable" not in caplog.text
    run.assert_not_called()


@pytest.mark.asyncio
async def test_image_and_json(monkeypatch):
    monkeypatch.setenv("OISHA_ASTRA_BACKGROUND", "1")
    run = AsyncMock(return_value="{}")
    monkeypatch.setattr(astra, "run", run)
    parts = [{"text": "read"}, {"inlineData": {"mimeType": "image/png", "data": "YQ=="}}]
    result = await astra.generate(parts, {"response_mime_type": "application/json"})
    assert result.text == "{}"
    assert "valid JSON" in run.await_args.args[0]
    assert run.await_args.args[1] == [b"a"]


@pytest.mark.asyncio
async def test_router_and_gemini_entrypoints(monkeypatch):
    from src.services.utils.free_ai_router import FreeAIProviderRouter
    from src.services.utils.gemini_failover.engine import generate_content_with_fallback

    monkeypatch.setenv("OISHA_ASTRA_BACKGROUND", "1")
    monkeypatch.setattr(astra, "run", AsyncMock(return_value="synthetic"))
    result = await FreeAIProviderRouter().generate_text("test")
    assert result.provider == "openai-codex" and result.model == astra.MODEL
    response, model = await generate_content_with_fallback(None, primary_model="unused", contents="test")
    assert response.text == "synthetic" and model == astra.MODEL


@pytest.mark.asyncio
async def test_video_extracted_before_astra(monkeypatch):
    from src.services.core.business_reply import media

    monkeypatch.setenv("OISHA_ASTRA_BACKGROUND", "1")
    extract = AsyncMock(return_value="synthetic transcript")
    run = AsyncMock(return_value="synthetic analysis")
    monkeypatch.setattr(media, "_extract", extract)
    monkeypatch.setattr(astra, "run", run)
    parts = [{"inlineData": {"mimeType": "video/mp4", "data": "YQ=="}}]
    assert await media.gemini(parts, "summarize", "existing", 500) == "synthetic analysis"
    extract.assert_awaited_once()
    assert "synthetic transcript" in run.await_args.args[0]


def test_local_image_skips_upload(monkeypatch, tmp_path):
    monkeypatch.setenv("OISHA_ASTRA_BACKGROUND", "1")
    path = tmp_path / "synthetic.png"
    path.write_bytes(b"synthetic")
    assert list(astra.parts(astra.image_input(None, path))) == [b"synthetic"]
