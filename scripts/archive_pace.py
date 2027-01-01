"""Pace amoCRM requests for archive scripts run under the shared systemd flock."""
from __future__ import annotations

import math
import os
import runpy
import secrets
import sys
import threading
import time
from datetime import UTC
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlsplit

import requests

original = requests.Session.send
lock = threading.Lock()
due = 0.0
GET_TEMPFAIL = 75


def retry_after_seconds(value: str) -> int:
    value = value.strip()
    if not value:
        return 0
    try:
        if value.isdecimal():
            return int(value)
        when = parsedate_to_datetime(value)
        if when.tzinfo is None:
            when = when.replace(tzinfo=UTC)
        return max(0, math.ceil(when.timestamp() - time.time()))
    except (ValueError, TypeError, OverflowError, OSError) as exc:
        raise SystemExit("archive stopped: invalid Retry-After") from exc


def _cooldown(delay: int = 0) -> float:
    """Exchange a wall-clock deadline between workers, never URLs or headers."""
    directory = os.getenv("OISHA_ARCHIVE_STATE_DIR")
    if not directory:
        return 0.0
    path = Path(directory) / "cooldown"
    try:
        until = float(path.read_text(encoding="ascii")) if path.exists() else 0.0
        if not math.isfinite(until):
            raise ValueError("invalid deadline")
        now = time.time()
        if delay and now + delay > until:
            until = now + delay
            pending = path.with_suffix(".tmp")
            pending.write_text(str(until), encoding="ascii")
            pending.replace(path)
        return max(0.0, until - now)
    except (OSError, ValueError, OverflowError) as exc:
        raise SystemExit("archive stopped: cooldown state unavailable") from exc


def _defer(replayable: bool) -> None:
    print("archive stopped safely on HTTP 429", flush=True)
    raise SystemExit(GET_TEMPFAIL if replayable else 1)


def _wait(budget: float, replayable: bool) -> float:
    global due
    with lock:
        pause = max(_cooldown(), due - time.monotonic())
        if pause > budget:
            _defer(replayable)
        time.sleep(pause)
        due = time.monotonic() + 1.1
        return budget - pause


def _limited(response, attempt: int, replayable: bool, retries: int) -> None:
    global due
    response.close()
    backoff = min(240, 30 * 2 ** attempt) + secrets.randbelow(6)
    delay = max(backoff, retry_after_seconds(response.headers.get("Retry-After", "")))
    with lock:
        _cooldown(delay)
        due = max(due, time.monotonic() + delay)
    if not replayable or attempt >= retries:
        _defer(replayable)
    print("archive HTTP 429 cooldown", delay, flush=True)


def paced(self, request, **kwargs):
    url = urlsplit(request.url)
    if not (url.hostname or "").endswith((".amocrm.ru", ".amocrm.com")):
        return original(self, request, **kwargs)
    replayable = request.method == "GET" and request.body is None
    daily = "--all-existing" in sys.argv
    retries, budget = (5, 3600) if daily else (2, 120)
    limits = transport = 0
    while True:
        budget = _wait(budget, replayable)
        try:
            response = original(self, request, **kwargs)
        except (requests.ConnectionError, requests.ReadTimeout,
                requests.exceptions.ChunkedEncodingError) as error:
            if (not replayable
                    or isinstance(error, (requests.exceptions.SSLError, requests.exceptions.ProxyError))):
                raise
            if transport >= 2:
                if daily:
                    print("archive GET transport retries exhausted", flush=True)
                    raise SystemExit(GET_TEMPFAIL) from error
                raise
            transport += 1
            print("archive GET retry", transport, type(error).__name__, flush=True)
            time.sleep(2 ** transport)
            continue
        status = response.status_code
        if status == 429:
            _limited(response, limits, replayable, retries)
            limits += 1
            continue
        if status == 403 or status >= 500:
            response.close()
            raise SystemExit(f"archive stopped on HTTP {status}")
        if request.method == "GET" and "/notes" in url.path and status not in (200, 204, 401):
            response.close()
            raise SystemExit(f"archive incomplete notes HTTP {status}")
        return response


if __name__ == "__main__":
    requests.Session.send = paced
    sys.argv.pop(0)
    sys.path[0] = os.path.dirname(os.path.abspath(sys.argv[0]))
    sys.path.insert(1, os.getcwd())
    runpy.run_path(sys.argv[0], run_name="__main__")
