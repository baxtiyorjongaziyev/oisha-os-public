"""A cached Google client must never share one TLS connection between threads."""
import subprocess
import sys
from pathlib import Path

import pytest
from google.auth.credentials import AnonymousCredentials
from googleapiclient.http import HttpRequest

from src.services.core import gcalendar, gcontacts, gdrive

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    ("module", "name", "version", "make"),
    [
        (gdrive, "drive", "v3", lambda s: s.files().list()),
        (gcalendar, "calendar", "v3", lambda s: s.calendarList().list()),
        (gcontacts, "people", "v1", lambda s: s.contactGroups().list()),
    ],
)
def test_each_request_owns_its_connection(module, name, version, make):
    service = module.build(name, version, credentials=AnonymousCredentials())
    first, second = make(service), make(service)

    assert isinstance(first, HttpRequest)
    assert first.http is not second.http
    assert first.http.http is not second.http.http
    # The token refresh inside AuthorizedHttp must not reuse a shared connection either.
    assert first.http._request.http is first.http.http
    # Resumable Drive uploads answer 308, which is not a redirect.
    assert 308 not in first.http.http.redirect_codes
    assert first.http.http.timeout


def test_main_enables_native_crash_traceback():
    source = (ROOT / "src" / "main.py").read_text(encoding="utf-8")
    assert source.index("faulthandler.enable()") < source.index("from src.entrypoint import")
    code = "import faulthandler; faulthandler.enable(); faulthandler._sigsegv()"
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30)
    assert "most recent call first" in result.stderr
