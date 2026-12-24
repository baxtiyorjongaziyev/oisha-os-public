"""Synthetic call fixtures. No CRM or provider access."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.services.call_analytics.recordings import backup_stt, recording_url
from src.services.utils import gemini_fallback
from src.services.utils.gemini_failover import engine


def test_ignore_web_links_and_preserve_recording_path():
    assert recording_url({"link": "https://t.me/test"}) is None
    assert recording_url({"url": "https://drive.google.com/file/d/abcogg/view"}) is None
    url = "https://example.moizvonki.ru/calls/123/ogg-more/"
    assert recording_url({"link": url}) == url
    assert recording_url({"link": "https://example.org/", "record": "https://cdn.test/a.mp3?q=1"}) == "https://cdn.test/a.mp3?q=1"
    assert recording_url({"note_type": "call_in", "params": {"link": "https://cdn.test/abc"}}) == "https://cdn.test/abc"


@pytest.mark.asyncio
async def test_audio_never_routes_to_text(monkeypatch):
    generate = AsyncMock(side_effect=RuntimeError("429 quota"))
    text = AsyncMock()
    monkeypatch.setattr(gemini_fallback, "_non_gemini_fallback", text)
    monkeypatch.setattr(engine, "model_candidates", lambda *a, **k: ["fake", "gemini-flash-latest"])
    with pytest.raises(RuntimeError):
        await engine.generate_content_with_fallback(
            SimpleNamespace(models=SimpleNamespace(generate_content=generate)),
            primary_model="fake", contents=[SimpleNamespace(inline_data=b"audio")],
        )
    text.assert_not_awaited()
    assert generate.await_count == 1


@pytest.mark.asyncio
async def test_backup_accepts_speech_and_rejects_loops():
    result = SimpleNamespace(provider="groq", model="test", text="Salom, logotip xizmati qancha turadi?")
    router = SimpleNamespace(transcribe_audio=AsyncMock(return_value=result))
    analyzer = SimpleNamespace(free_ai_router=router)
    assert await backup_stt(analyzer, b"audio", "audio/mpeg") == result.text
    assert analyzer._last_stt_source == "groq/test"
    assert router.transcribe_audio.await_args.kwargs["cloudflare_model"] == "@cf/openai/whisper-large-v3-turbo"
    result.text = "әр " * 30
    assert await backup_stt(analyzer, b"audio", "audio/mpeg") is None


@pytest.mark.asyncio
async def test_invalid_provider_json_retries_structured_analysis(monkeypatch):
    from src.services.call_analytics.analyzer import CallAnalyzer

    analyzer = CallAnalyzer(None)
    analyzer.free_ai_router = SimpleNamespace(
        generate_text=AsyncMock(return_value=SimpleNamespace(text="{invalid"))
    )
    fallback = AsyncMock(return_value={"summary": "Mijoz narxni soʻradi.", "category": "Mijoz"})
    monkeypatch.setattr("src.services.call_analytics.recordings.structured_call", fallback)
    result = await analyzer._analyze_transcript_free_ai("Logotip qancha turadi?", 15)
    assert result["summary"] == "Mijoz narxni soʻradi."
    fallback.assert_awaited_once()


def test_drive_download_link_preserves_parameters_only_for_recordings():
    url = "https://drive.google.com/uc?export=download&id=example&resourcekey=abc"
    assert recording_url({"note_type": "call_in", "params": {"link": url}}) == url
    assert recording_url({"record_url": url}) == url
    assert recording_url({"note_type": "common", "params": {"link": url}}) is None


@pytest.mark.asyncio
async def test_structured_call_requests_outcome_and_confidence():
    from src.services.call_analytics.recordings import structured_call
    from src.services.core.sales_playbook import ALL_OUTCOMES
    from unittest.mock import MagicMock

    router = MagicMock()
    router._request = AsyncMock()
    router._request.return_value.json = lambda: {"result": {"response": {"natija": "aniqlanmadi"}}}
    await structured_call(router, "Salom")
    schema = router._request.await_args.kwargs["json"]["response_format"]["json_schema"]
    assert {"natija", "natija_ishonch"} <= set(schema["required"])
    assert schema["properties"]["natija"]["enum"] == list(ALL_OUTCOMES)
    assert schema["properties"]["natija_ishonch"]["maximum"] == 1
