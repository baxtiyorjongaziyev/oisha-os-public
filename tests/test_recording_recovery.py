"""Synthetic CRM and Moizvonki data only. No CRM writes, messaging or audio services."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from requests import Response

from src.services.call_analytics import moizvonki_calls
from src.services.call_analytics.runner import CallRunnerMixin
from src.services.call_analytics.transcriber import CallTranscriberMixin

HOST = "synthetic.moizvonki.ru"
URL = f"https://{HOST}/calls/recordings/old.mp3"
NEW = f"https://{HOST}/calls/recordings/new.mp3"
STAMP = 1700000000
# Synthetic MPEG-1 Layer III frames at 128 kbps, 44.1 kHz.
MP3 = (b"\xff\xfb\x90\x00" + bytes(413)) * 2


class Reader(CallRunnerMixin, CallTranscriberMixin):
    def __init__(self):
        self._settings = SimpleNamespace(MOIZVONKI_DOMAIN=HOST)
        self.amocrm = Mock()
        self.max_audio_mb = 1
        self._moizvonki_session = Mock()
        self._login_moizvonki = Mock(side_effect=AssertionError("unexpected login"))
        self._is_call_processed = AsyncMock(return_value=False)
        self._queue_salescoach_voice = Mock()
        self._transcribe_inline = AsyncMock(return_value=None)


def response(status, url, body=b"", mime="audio/mpeg"):
    result = Response()
    result.status_code, result.url = status, url
    result._content, result._content_consumed = body, True
    result.headers["Content-Type"] = mime
    return result


@pytest.fixture
def scenario(monkeypatch):
    reader = Reader()
    reader._moizvonki_session.get.return_value = response(404, URL)
    note = {
        "note_type": "call_in", "created_at": STAMP,
        "params": {"source": "moizvonkiru", "uniq": "92", "link": URL, "duration": 31},
    }
    row = {"db_call_id": 92, "start_time": STAMP, "duration": 31, "answered": 1, "recording": NEW}
    page = {"results": [row], "results_remains": 0}
    post = Mock(return_value=Mock(status_code=200, json=Mock(return_value=page)))
    get = Mock(return_value=response(200, NEW, MP3))
    monkeypatch.setenv("MOIZVONKI_EMAIL", "synthetic@example.test")
    monkeypatch.setenv("MOIZVONKI_API_KEY", "synthetic")
    monkeypatch.setattr(moizvonki_calls.requests, "post", post)
    monkeypatch.setattr(moizvonki_calls.requests, "get", get)
    return SimpleNamespace(reader=reader, note=note, row=row, page=page, post=post, get=get)


@pytest.mark.asyncio
async def test_original_note_reaches_lookup_and_only_verified_audio_reaches_pipeline(scenario):
    s = scenario
    assert not await s.reader._process_single_call_note(
        s.note, 1, [], "", "", None, False, False, 0, None,
    )
    s.post.assert_called_once()
    assert s.post.call_args.args == (f"https://{HOST}/api/v1",)
    assert s.post.call_args.kwargs["allow_redirects"] is False
    payload = s.post.call_args.kwargs["json"]
    assert payload["action"] == "calls.list"
    assert (payload["from_date"], payload["to_date"]) == (STAMP - 60, STAMP + 60)
    s.get.assert_called_once()
    assert s.get.call_args.args == (NEW,)
    assert s.get.call_args.kwargs["allow_redirects"] is False
    assert s.get.call_args.kwargs["stream"] is True
    s.reader._transcribe_inline.assert_awaited_once()
    assert s.reader._transcribe_inline.await_args.args == (MP3, "audio/mpeg")
    s.reader._login_moizvonki.assert_not_called()
    assert not s.reader.amocrm.mock_calls


@pytest.mark.asyncio
async def test_excluded_note_phone_is_not_fetched_even_with_another_lead_phone(scenario):
    s = scenario
    s.note["params"]["phone"] = "550009007"
    s.reader._settings.EXCLUDED_PHONES = ["550009007"]
    assert not await s.reader._process_single_call_note(
        s.note, 1, [], "555010001", "", None, False, False, 0, None,
    )
    s.reader._moizvonki_session.get.assert_not_called()
    s.post.assert_not_called()
    s.get.assert_not_called()
    s.reader._queue_salescoach_voice.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [200, 302, 410, 429, 503])
async def test_no_lookup_for_any_status_except_404(scenario, status):
    s = scenario
    s.reader._moizvonki_session.get.return_value = response(status, URL, MP3)
    result = await s.reader._fetch_audio_bytes(URL, note=s.note)
    assert result == ((MP3, "audio/mpeg") if status == 200 else None)
    s.post.assert_not_called()
    s.get.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", [
    "url-only", "common", "wrong-source", "no-uniq", "synthetic-id", "missing-date", "missing-duration",
    "mismatched-link", "redirected-404", "different-final-url", "other-tenant", "other-domain",
    "http", "alternate-port", "user-info", "missing-credentials",
])
async def test_never_look_up_unverified_original(scenario, monkeypatch, case):
    s = scenario
    note, params = s.note, s.note["params"]
    original = s.reader._moizvonki_session.get.return_value
    url = URL
    if case == "url-only":
        note = None
    elif case == "common":
        note["note_type"] = "common"
    elif case == "wrong-source":
        params["source"] = "other"
    elif case == "no-uniq":
        params.pop("uniq")
        note["id"] = 92
    elif case == "synthetic-id":
        params["uniq"] = "lead-1-fake"
    elif case == "missing-date":
        note.pop("created_at")
    elif case == "missing-duration":
        params["duration"] = 0
    elif case == "mismatched-link":
        params["link"] = NEW
    elif case == "redirected-404":
        original.history = [response(302, URL)]
    elif case == "different-final-url":
        original.url = NEW
    elif case in {"other-tenant", "other-domain"}:
        s.reader._settings.MOIZVONKI_DOMAIN = "other.moizvonki.ru" if case == "other-tenant" else "example.test"
    elif case == "missing-credentials":
        monkeypatch.delenv("MOIZVONKI_API_KEY")
    else:
        url = original.url = params["link"] = {
            "http": URL.replace("https:", "http:"),
            "alternate-port": URL.replace(HOST, HOST + ":8333"),
            "user-info": URL.replace(HOST, "someone@" + HOST),
        }[case]
    assert await s.reader._fetch_audio_bytes(url, note=note) is None
    s.post.assert_not_called()
    s.get.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("changes", [
    {"db_call_id": 99}, {"db_call_id": None}, {"answered": 0}, {"duration": 30},
    {"start_time": STAMP + 1}, {"recording": None}, {"recording": URL},
    {"recording": NEW.replace(HOST, "other.moizvonki.ru")},
    {"recording": NEW.replace(HOST, HOST + ".example.test")},
    {"recording": NEW.replace("https:", "http:")},
    {"recording": NEW.replace(HOST, HOST + ":8999")},
    {"recording": NEW.replace(HOST, "user@" + HOST)},
    {"recording": NEW.replace("new.mp3", "../new.mp3")},
    {"recording": NEW.replace("new.mp3", "%2e%2e/new.mp3")},
    {"recording": NEW.replace("new.mp3", "..\\new.mp3")},
    {"recording": NEW.replace("new.mp3", "/new.mp3")},
    {"recording": NEW.replace("/calls/recordings/", "/other/")},
    {"recording": NEW + "#fragment"}, {"recording": NEW + "?query=1"},
])
async def test_unmatched_or_untrusted_replacement_is_never_downloaded(scenario, changes):
    s = scenario
    s.note["params"]["phone"] = s.row["client_number"] = "550009007"
    s.row.update(changes)
    assert await s.reader._fetch_audio_bytes(URL, note=s.note) is None
    s.post.assert_called_once()
    s.get.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["ambiguous", "incomplete", "redirect", "throttled", "error"])
async def test_no_second_lookup_and_no_partial_results(scenario, case, caplog, capsys):
    s = scenario
    if case == "ambiguous":
        s.page["results"].append(dict(s.row, recording=NEW + "2"))
    elif case == "incomplete":
        s.page.update(results_remains=1, results_next_offset=100)
    elif case == "error":
        s.post.side_effect = RuntimeError("private-test-value " + URL)
    else:
        s.post.return_value.status_code = 307 if case == "redirect" else 429
    assert await s.reader._fetch_audio_bytes(URL, note=s.note) is None
    s.post.assert_called_once()
    s.get.assert_not_called()
    logs = caplog.text + str(capsys.readouterr())
    assert "private-test-value" not in logs and "old.mp3" not in logs


@pytest.mark.asyncio
@pytest.mark.parametrize("status, mime, data", [
    (302, "audio/mpeg", MP3), (404, "audio/mpeg", MP3), (206, "audio/mpeg", MP3),
    (200, "text/html", MP3), (200, "application/json", MP3),
    (200, "audio/mpeg", b"<html>login</html>" * 10), (200, "audio/mpeg", b"ID3" + bytes(256)),
    (200, "audio/mpeg", b"not an audio file" * 20), (200, "audio/mpeg", MP3[:200]),
    (200, "audio/mpeg", MP3.ljust(60027, b"x")),
    (200, "audio/mpeg", MP3.ljust(1024 * 1024 + 1, b"x")),
], ids=["redirect", "missing", "partial", "html", "json", "spoofed", "tag-only",
        "not-audio", "truncated", "dummy", "too-large"])
async def test_invalid_replacement_remains_pending(scenario, status, mime, data):
    s = scenario
    s.get.return_value = response(status, NEW, data, mime)
    assert await s.reader._fetch_audio_bytes(URL, note=s.note) is None
    s.post.assert_called_once()
    s.get.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["size", "compressed", "wrong-length", "history", "final-url"])
async def test_stream_limits_and_response_identity(scenario, change):
    s = scenario
    result = s.get.return_value
    result.iter_content = Mock(wraps=result.iter_content)
    if change == "size":
        result.headers["Content-Length"] = str(1024 * 1024 + 1)
    elif change == "compressed":
        result.headers["Content-Encoding"] = "gzip"
    elif change == "history":
        result.history = [response(302, NEW)]
    elif change == "final-url":
        result.url = URL
    else:
        result.headers["Content-Length"] = str(len(MP3) + 1)
    assert await s.reader._fetch_audio_bytes(URL, note=s.note) is None
    if change != "wrong-length":
        result.iter_content.assert_not_called()


@pytest.mark.asyncio
async def test_valid_mp3_with_tag_and_binary_mime(scenario):
    s = scenario
    s.row.update(db_call_id="92", start_time=str(STAMP), duration="31", answered=True)
    s.note.update(note_type="call_out")
    tagged = b"ID3\x04" + bytes(6) + MP3
    s.get.return_value = response(200, NEW, tagged, "application/octet-stream")
    assert await s.reader._fetch_audio_bytes(URL, note=s.note) == (tagged, "audio/mpeg")
