"""«Hamma qurilmadan chiqish» egasining eski kirishlarini yopadi, xodimlarnikiga tegmaydi."""
import time

import pytest
from fastapi.testclient import TestClient

from src.api import auth_service, web_auth_store as store
from src.api_server import app
from src.settings import settings

JWT = "synthetic-signout-everywhere-key-at-least-32-bytes"
OWNER_ID = 12345
PATH = "/api/auth/signout-everywhere"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "_DB_PATH", tmp_path / "web_auth.db")
    monkeypatch.setenv("JWT_SECRET", JWT)
    monkeypatch.setenv("ALLOW_INSECURE_COOKIES", "1")
    monkeypatch.setattr(settings, "OWNER_ID", OWNER_ID, raising=False)
    return TestClient(app, follow_redirects=False)


def _token(role="owner", user_id=OWNER_ID, method=None):
    return auth_service.issue_session_jwt(
        user_id=user_id, username="u", first_name="U", role=role, secret=JWT, auth_method=method)


def _status(client, token, path=PATH, method="GET", **headers):
    client.cookies.clear()
    return client.request(method, path, headers={"Cookie": f"oisha_token={token}", **headers})


def test_every_owner_session_ends_and_staff_stay(client, monkeypatch):
    phone, password, key = _token(), _token(user_id=900000001, method="pwd"), _token(user_id=1)
    admin = _token("admin", 777)
    code = store.issue_tg_otp_code(OWNER_ID, "u", "U", role="owner")
    assert all(_status(client, t).status_code == 200 for t in (phone, password, key))

    done = _status(client, phone, method="POST")
    assert done.status_code == 200
    assert "oisha_token=" in done.headers["set-cookie"] and "max-age=0" in done.headers["set-cookie"].lower()

    for old in (phone, password, key):
        assert _status(client, old).status_code == 401
        assert auth_service.decode_session_jwt(old, JWT) is None
        assert _status(client, old, "/api/auth/telegram/login").status_code == 200  # not resumed
        assert _status(client, old, "/api/auth/password/setup").status_code == 303
    assert auth_service.decode_session_jwt(admin, JWT)
    assert _status(client, admin).status_code == 403  # still signed in, but not the owner
    assert store.poll_tg_login_state(f"otp_{code}") is None

    later = time.time() + 2
    monkeypatch.setattr(auth_service.time, "time", lambda: later)
    fresh = _token()
    monkeypatch.setattr(auth_service.jwt.api_jwt.PyJWT, "_validate_iat", lambda *a, **k: None)
    assert auth_service.decode_session_jwt(fresh, JWT)


@pytest.mark.parametrize("role", ["admin", "targetolog", "viewer"])
def test_only_the_owner_can_press_it(client, role):
    owner = _token()
    assert _status(client, _token(role, 777), method="POST").status_code == 403
    assert client.post(PATH).status_code == 401
    assert _status(client, owner).status_code == 200


def test_another_site_cannot_press_it(client):
    owner = _token()
    assert _status(client, owner, method="POST", **{"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert _status(client, owner).status_code == 200


def test_unreadable_store_rejects_owner_sessions(client, monkeypatch):
    def broken(role):
        raise OSError("disk")

    monkeypatch.setattr(store, "role_session_cutoff", broken)
    assert auth_service.decode_session_jwt(_token(), JWT) is None
    assert _status(client, _token()).status_code == 401


def test_panel_shows_the_link_to_the_owner_only(client):
    console = "/api/crm/parallel/console"
    assert PATH in _status(client, _token(), console).text
    assert PATH not in _status(client, _token("admin", 777), console).text
