"""Synthetic request sequences, no live CRM access or real sleeps."""
from email.utils import formatdate
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests

from scripts import archive_pace as pace


@pytest.fixture
def worker(tmp_path, monkeypatch):
    now = 1_800_000_000.0
    sent = []
    responses = []

    def advance(seconds):
        nonlocal now
        now += seconds

    def fake_send(_session, _request, **kwargs):
        sent.append(now)
        result = responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    def run(*outcomes, method="GET", body=None, host="test.amocrm.ru"):
        responses.extend(outcomes)
        request = SimpleNamespace(
            url=f"https://{host}/api/v4/leads/1/notes", method=method, body=body
        )
        return pace.paced(None, request, timeout=30)

    clock = SimpleNamespace(time=lambda: now, monotonic=lambda: now, sleep=advance)
    monkeypatch.setattr(pace, "time", clock)
    monkeypatch.setattr(pace, "original", fake_send)
    monkeypatch.setattr(pace, "due", 0.0)
    monkeypatch.setattr(pace.sys, "argv", ["archive.py", "--recent", "100"])
    monkeypatch.setenv("OISHA_ARCHIVE_STATE_DIR", str(tmp_path))
    return SimpleNamespace(run=run, sent=sent, now=clock.time)


def reply(status, retry=None):
    return Mock(status_code=status, headers={"Retry-After": retry} if retry else {})


def test_unrelated_429s_do_not_abort_scan(worker):
    for _ in range(4):
        limited = reply(429)
        assert worker.run(limited, reply(200)).status_code == 200
        limited.close.assert_called_once()
        assert 30 <= worker.sent[-1] - worker.sent[-2] <= 35


def test_spacing_and_domain_boundary(worker):
    worker.run(reply(200))
    worker.run(reply(429), host="notamocrm.ru")
    worker.run(reply(204), host="drive-b.amocrm.com")
    assert worker.sent[0] == worker.sent[1]
    assert worker.sent[2] - worker.sent[1] == pytest.approx(1.1)


@pytest.mark.parametrize("as_date", [True, False])
def test_retry_after_never_shortened(worker, as_date):
    retry = formatdate(worker.now() + 86, usegmt=True) if as_date else "86"
    worker.run(reply(429, retry), reply(200))
    assert 86 <= worker.sent[-1] - worker.sent[0] < 90


def test_get_exhaustion_protects_next_worker(worker):
    with pytest.raises(SystemExit) as exc:
        worker.run(reply(429), reply(429), reply(429, "140"))
    assert exc.value.code == 75
    assert len(worker.sent) == 3
    assert 60 <= worker.sent[-1] - worker.sent[-2] <= 65
    pace.due = 0.0
    pace.sys.argv = ["archive.py", "--all-existing"]
    worker.run(reply(200))
    assert worker.sent[-1] - worker.sent[-2] >= 140


def test_daily_can_recover_on_fifth_retry(worker):
    pace.sys.argv = ["archive.py", "--all-existing"]
    worker.run(*(reply(429) for _ in range(5)), reply(200))
    assert len(worker.sent) == 6
    assert worker.sent[-1] - worker.sent[0] <= 720


def test_daily_honors_extended_server_delay_without_restart_loop(worker):
    pace.sys.argv = ["archive.py", "--all-existing"]
    worker.run(reply(429, "1200"), reply(200))
    assert worker.sent[-1] - worker.sent[0] == 1200


def test_exhausted_daily_connection_retries_defer_job(worker):
    pace.sys.argv = ["archive.py", "--all-existing"]
    with pytest.raises(SystemExit) as exc:
        worker.run(*(requests.ReadTimeout() for _ in range(3)))
    assert exc.value.code == 75


def test_too_long_retry_after_defers_before_another_request(worker):
    with pytest.raises(SystemExit) as exc:
        worker.run(reply(429, "420"))
    assert exc.value.code == 75
    pace.due = 0.0
    with pytest.raises(SystemExit) as exc:
        worker.run(reply(200))
    assert exc.value.code == 75
    assert len(worker.sent) == 1


def test_cumulative_read_wait_is_bounded(worker):
    with pytest.raises(SystemExit) as exc:
        worker.run(reply(429, "77"), reply(429, "81"))
    assert exc.value.code == 75
    assert len(worker.sent) == 2
    assert worker.sent[-1] - worker.sent[0] == 77


def test_shared_cooldown_is_honored_before_writing(worker):
    with pytest.raises(SystemExit):
        worker.run(reply(429, "54"), method="POST")
    pace.due = 0.0
    worker.run(reply(200), method="DELETE")
    assert worker.sent[-1] - worker.sent[0] == 54


def test_bad_state_refuses_request(worker, tmp_path):
    (tmp_path / "cooldown").write_text("nan", encoding="ascii")
    with pytest.raises(SystemExit, match="cooldown state unavailable"):
        worker.run(reply(200))
    assert not worker.sent


def test_malformed_retry_after_stops_closed(worker):
    with pytest.raises(SystemExit, match="invalid Retry-After"):
        worker.run(reply(429, "invalid"))
    assert len(worker.sent) == 1


@pytest.mark.parametrize(("method", "body"), [("POST", None), ("DELETE", None), ("GET", "data")])
def test_nonreplayable_requests_never_auto_restart(worker, method, body):
    with pytest.raises(SystemExit) as exc:
        worker.run(reply(429), method=method, body=body)
    assert exc.value.code != 75
    assert len(worker.sent) == 1


@pytest.mark.parametrize("status", [403, 503, 400])
def test_forbidden_server_errors_and_incomplete_notes_stop(worker, status):
    with pytest.raises(SystemExit) as exc:
        worker.run(reply(status))
    assert exc.value.code != 75
    assert len(worker.sent) == 1


def test_transient_get_budget_is_separate(worker):
    worker.run(requests.ConnectionError(), reply(429), requests.ReadTimeout(), reply(200))
    assert len(worker.sent) == 4


@pytest.mark.parametrize(("method", "error", "count"), [
    ("GET", requests.ConnectionError, 3),
    ("GET", requests.exceptions.ProxyError, 1),
    ("GET", requests.exceptions.SSLError, 1),
    ("POST", requests.ReadTimeout, 1),
])
def test_transport_retry_limits(worker, method, error, count):
    with pytest.raises(error):
        worker.run(*(error() for _ in range(count)), method=method)
    assert len(worker.sent) == count
