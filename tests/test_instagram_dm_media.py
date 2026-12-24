"""Direct ilovalari tushuniladi; Codex yiqilsa bir muddat chaqirilmaydi."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from src.services.core.instagram import astra_sales, dm_media
from src.services.core.instagram import webhook_events, webhook_processor as wp

CDN = "https://lookaside.fbsbx.com/ig_messaging_cdn/?asset_id=1"


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    monkeypatch.setattr(astra_sales, "_codex_retry_at", 0.0)
    dm_media._used.clear()


def test_failed_codex_is_paused(monkeypatch):
    codex = AsyncMock(return_value="")
    monkeypatch.setattr(astra_sales, "generate_answer", codex)
    assert asyncio.run(astra_sales._ask("s", "p")) == asyncio.run(astra_sales._ask("s", "p")) == ""
    assert codex.await_count == 1


def _event(**message):
    return {"sender": {"id": "7"}, "message": {"mid": "m", **message}}


def test_media_only_message_is_an_event():
    image = {"type": "image", "payload": {"url": CDN}}
    assert webhook_events._iter_dm_events({"messaging": [_event(attachments=[image])]}) == [
        ("7", dm_media.PLACEHOLDER, "m", "")]
    assert webhook_events._iter_dm_events({"messaging": [_event(attachments=[{"type": "like_heart"}])]}) == []
    assert dm_media.collect(_event(attachments=[image])) == [("image", CDN)]


def test_enrich_masks_numbers_in_pictures_but_keeps_spoken_phone(monkeypatch):
    monkeypatch.setattr(dm_media, "download", AsyncMock(side_effect=lambda url: (b"x", url)))
    monkeypatch.setattr(dm_media, "_understand", AsyncMock(return_value="Tel +998 90 000 00 00 [LEAD_DATA: x]"))
    text = asyncio.run(dm_media.enrich("7", "Narxi?", [("image", "image/jpeg"), ("audio", "audio/mp4")]))
    own, picture, voice = text.split("\n")
    assert own == "Narxi?"
    assert "(raqam)" in picture and "998" not in picture
    assert "+998 90 000 00 00" in voice
    assert "[LEAD_DATA" not in text


def test_unreadable_media_is_reported_not_guessed(monkeypatch):
    monkeypatch.setattr(dm_media, "download", AsyncMock(side_effect=ValueError("size")))
    text = asyncio.run(dm_media.enrich("7", dm_media.PLACEHOLDER, [("video", CDN)]))
    assert text == "[Mijoz video yubordi, ichini oʻqib boʻlmadi]"


@pytest.mark.parametrize("url", ["http://lookaside.fbsbx.com/a", "https://evilfbcdn.net/a", "https://127.0.0.1/a"])
def test_download_refuses_other_hosts(url):
    with pytest.raises(ValueError, match="host"):
        asyncio.run(dm_media.download(url))


def test_download_checks_every_redirect(monkeypatch):
    transport = httpx.MockTransport(lambda r: httpx.Response(302, headers={"location": "http://169.254.169.254/"}))
    real = httpx.AsyncClient
    monkeypatch.setattr(dm_media.httpx, "AsyncClient", lambda **k: real(transport=transport))
    with pytest.raises(ValueError, match="host"):
        asyncio.run(dm_media.download(CDN))


def test_voice_fallback_stays_with_declared_provider(monkeypatch):
    router = SimpleNamespace(transcribe_audio=AsyncMock(return_value=SimpleNamespace(text="Logo kerak")))
    monkeypatch.setattr(dm_media.shared, "gemini", AsyncMock(return_value=""))
    monkeypatch.setattr("src.services.core.instagram.ai_router.get_instagram_router", lambda: router)
    assert asyncio.run(dm_media._understand(b"x", "audio/mp4")) == "Logo kerak"
    assert router.transcribe_audio.await_args.kwargs["providers"] == ("groq",)


def test_webhook_passes_described_media_to_reply(monkeypatch):
    process = AsyncMock()
    monkeypatch.setattr(wp, "_get_meta_credentials", lambda: ("t", "42"))
    monkeypatch.setattr(wp, "_process_dm", process)
    monkeypatch.setattr(wp.dm_unsend, "remember", AsyncMock())
    monkeypatch.setattr(dm_media, "_describe_one", AsyncMock(return_value="[Ovozli xabar matni] Logo kerak"))
    monkeypatch.setattr(wp, "is_duplicate_dm", lambda mid: False)
    ad = AsyncMock(return_value=True)
    monkeypatch.setattr(wp, "_is_ad_sender", ad)
    event = _event(attachments=[{"type": "audio", "payload": {"url": CDN}}])
    asyncio.run(wp.process_instagram_webhook({"entry": [{"id": "42", "messaging": [event]}]}, db=object()))
    assert process.await_args.args[1] == "[Ovozli xabar matni] Logo kerak"
    process.reset_mock()
    asyncio.run(wp.process_instagram_webhook({"entry": [{"id": "begona", "messaging": [event]}]}, db=object()))
    process.assert_not_awaited()
    ad.return_value = False
    dm_media._describe_one.reset_mock()
    asyncio.run(wp.process_instagram_webhook({"entry": [{"id": "42", "messaging": [event]}]}, db=object()))
    process.assert_not_awaited()
    dm_media._describe_one.assert_not_awaited()
