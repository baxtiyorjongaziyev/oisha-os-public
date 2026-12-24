"""Synthetic HTTP responses only. No recording, account or network access."""

from unittest.mock import Mock

import pytest
from requests import Response

from src.services.call_analytics import transcriber


URL = "https://synthetic.moizvonki.ru/calls/recordings/test.mp3"
AUDIO = b"synthetic test audio"


def response(status, body=b"", url=URL):
    result = Response()
    result.status_code = status
    result.url = url
    result._content = body
    result.headers["Content-Type"] = "audio/mpeg"
    return result


@pytest.fixture
def recording(monkeypatch):
    reader = transcriber.CallTranscriberMixin()
    reader.amocrm = Mock()
    reader._moizvonki_session = Mock()
    reader._login_moizvonki = Mock(return_value=None)
    public = Mock(side_effect=AssertionError("unexpected public request"))
    monkeypatch.setattr(transcriber._requests, "get", public)
    return reader, public


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [404, 410, 429, 503])
async def test_recording_failure_does_not_reauthenticate_or_duplicate(recording, status):
    reader, public = recording
    session = reader._moizvonki_session
    session.get.side_effect = [response(status), response(200, AUDIO)]
    assert await reader._fetch_audio_bytes(URL) is None
    session.get.assert_called_once()
    reader._login_moizvonki.assert_not_called()
    public.assert_not_called()
    assert reader._moizvonki_session is session
    assert await reader._fetch_audio_bytes(URL) == (AUDIO, "audio/mpeg")


@pytest.mark.asyncio
@pytest.mark.parametrize("expired", [
    response(401),
    response(403),
    response(200, b"x" * 60027),
    response(200, b"<form>", "https://synthetic.moizvonki.ru/accounts/login/?next=test"),
], ids=["unauthorized", "forbidden", "dummy", "login-redirect"])
async def test_recording_login_refreshes_once_on_auth_signal(recording, expired):
    reader, public = recording
    reader._moizvonki_session.get.return_value = expired
    fresh = Mock()
    fresh.get.return_value = response(200, AUDIO)
    reader._login_moizvonki.return_value = fresh
    assert await reader._fetch_audio_bytes(URL) == (AUDIO, "audio/mpeg")
    reader._login_moizvonki.assert_called_once()
    fresh.get.assert_called_once()
    public.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("again", [
    response(404), response(200, b"x" * 60027),
    response(200, b"<form>", "https://synthetic.moizvonki.ru/accounts/login/"),
], ids=["missing", "dummy", "second-login-redirect"])
async def test_refreshed_recording_cannot_trigger_a_second_login(recording, again):
    reader, public = recording
    reader._moizvonki_session.get.return_value = response(401)
    fresh = Mock()
    fresh.get.return_value = again
    reader._login_moizvonki.return_value = fresh
    assert await reader._fetch_audio_bytes(URL) is None
    reader._login_moizvonki.assert_called_once()
    fresh.get.assert_called_once()
    public.assert_not_called()


@pytest.mark.asyncio
async def test_public_recording_when_no_session_available(recording):
    reader, public = recording
    reader._moizvonki_session = None
    public.side_effect = [response(200, AUDIO)]
    assert await reader._fetch_audio_bytes(URL) == (AUDIO, "audio/mpeg")
    public.assert_called_once_with(URL, headers={}, timeout=90, stream=False)
    reader.amocrm._get_headers.assert_not_called()


@pytest.mark.asyncio
async def test_amocrm_authenticated_request_can_still_fall_back_to_public(recording):
    reader, public = recording
    url = "https://synthetic.amocrm.ru/test.mp3"
    reader.amocrm._get_headers.return_value = {"X-Test": "synthetic"}
    public.side_effect = [response(403, url=url), response(200, AUDIO, url=url)]
    assert await reader._fetch_audio_bytes(url) == (AUDIO, "audio/mpeg")
    assert [c.kwargs["headers"] for c in public.call_args_list] == [{"X-Test": "synthetic"}, {}]
    reader._login_moizvonki.assert_not_called()
