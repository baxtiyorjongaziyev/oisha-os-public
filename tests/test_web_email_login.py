"""Email + parol bilan kirish: faqat owner yaratgan hisoblar, urinishlar cheklanadi."""
import pytest
from unittest.mock import AsyncMock
from fastapi.testclient import TestClient

from src.api import web_auth_store as store
from src.services.api_server.core import app

JWT = "test-dedicated-jwt-secret-at-least-32-bytes-long!"
GOOD = "correct-horse-battery"


@pytest.fixture
def client(tmp_path, monkeypatch):
    from src.api import owner_password

    monkeypatch.setattr(owner_password, "send_owner_alert", AsyncMock(return_value=True))
    monkeypatch.setattr(store, "_DB_PATH", tmp_path / "web_auth.db")
    monkeypatch.setenv("JWT_SECRET", JWT)
    store._failures.clear()
    store.set_user_password("boss@example.com", GOOD, role="owner", name="Boss")
    return TestClient(app, follow_redirects=False)


def _login(client, email="boss@example.com", password=GOOD, **extra):
    return client.post("/api/auth/email/login", data={"email": email, "password": password, **extra})


def test_login_page_has_email_form(client):
    res = client.get("/api/auth/telegram/login")
    assert res.status_code == 200
    assert 'action="/api/auth/email/login"' in res.text


BROWSER = {"Accept": "text/html,application/xhtml+xml,*/*;q=0.8"}
BOARD = "/api/crm/parallel/console"


def test_browser_shows_credentials_first_and_manual_alternatives(client):
    page = client.get("/api/auth/telegram/login", params={"next": BOARD}, headers=BROWSER)
    assert page.text.index('action="/api/auth/email/login"') < page.text.index("https://t.me/")
    assert 'autocomplete="username"' in page.text
    assert 'autocomplete="current-password"' in page.text
    assert 'href="/api/auth/password/setup"' in page.text
    assert 'aria-controls="password"' in page.text
    assert 'action="/api/auth/token/login"' in page.text
    assert 'action="/api/auth/telegram/otp"' in page.text
    assert "Tasdiqlash kutilmoqda..." not in page.text
    assert "telegram.org/js/" not in page.text


def test_browser_keeps_login_and_safe_return_on_failure_without_echoing_password(client):
    password = "never-echo-this-" + "x" * 8
    bad = client.post("/api/auth/email/login", headers=BROWSER, data={
        "email": " Boss@Example.com ", "password": password, "next": BOARD,
    })
    assert bad.status_code == 401 and "text/html" in bad.headers["content-type"]
    assert bad.headers["cache-control"] == "no-store"
    assert 'role="alert"' in bad.text and "Email yoki parol" in bad.text
    assert 'value="boss@example.com"' in bad.text
    assert f'name="next" value="{BOARD}"' in bad.text
    assert 'href="/api/auth/password/setup"' in bad.text
    assert password not in bad.text and "set-cookie" not in bad.headers
    good = client.post("/api/auth/email/login", headers=BROWSER, data={
        "email": "boss@example.com", "password": GOOD, "next": BOARD,
    })
    assert good.status_code == 303 and good.headers["location"] == BOARD


def test_browser_escapes_invalid_email_and_drops_unknown_destinations(client):
    bad = client.post("/api/auth/email/login", headers=BROWSER, data={
        "email": 'a"><img src=x>@example.com', "password": GOOD, "next": "https://outside.example/",
    })
    assert bad.status_code == 401
    assert '<img src=x>' not in bad.text and "outside.example" not in bad.text
    assert 'role="alert"' in bad.text and "Email yoki parol" in bad.text


def test_browser_lockout_stays_in_form_and_api_keeps_json(client):
    for _ in range(5):
        assert _login(client, password="incorrect").status_code == 401
    data = {"email": "boss@example.com", "password": GOOD}
    locked = client.post("/api/auth/email/login", headers=BROWSER, data=data)
    assert locked.status_code == 429 and "15 daqiqa" in locked.text
    assert 'role="alert"' in locked.text and "set-cookie" not in locked.headers
    api = client.post("/api/auth/email/login", headers={"Accept": "application/json"}, data=data)
    assert api.status_code == 429 and "detail" in api.json()


def test_correct_password_sets_session_cookie(client):
    res = _login(client)
    assert res.status_code == 303
    assert "oisha_token=" in res.headers.get("set-cookie", "")
    assert "httponly" in res.headers["set-cookie"].lower()


def test_email_is_case_insensitive(client):
    assert _login(client, email="  BOSS@Example.com ").status_code == 303


def test_wrong_password_and_unknown_user_look_identical(client):
    wrong = _login(client, password="wrong-password-123")
    unknown = _login(client, email="nobody@example.com")
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()
    assert "set-cookie" not in wrong.headers


def test_login_never_creates_accounts(client):
    _login(client, email="new@example.com", password="some-long-password-1")
    assert store.authenticate_email("new@example.com", "some-long-password-1") is None


def test_short_password_rejected_on_create(client):
    with pytest.raises(ValueError):
        store.set_user_password("short@example.com", "x" * (store.MIN_PASSWORD_LENGTH - 1))


def test_throttle_after_five_failures_then_blocks_correct_password(client):
    for _ in range(5):
        assert _login(client, password="bad-password-000").status_code == 401
    assert _login(client, password="bad-password-000").status_code == 429
    assert _login(client).status_code == 429


def test_success_clears_failure_counter(client):
    for _ in range(4):
        _login(client, password="bad-password-000")
    assert _login(client).status_code == 303
    assert _login(client, password="bad-password-000").status_code == 401


def test_next_redirect_is_whitelisted(client):
    ok = _login(client, next="/api/marketing/capi/console")
    assert ok.headers["location"] == "/api/marketing/capi/console"
    evil = _login(client, next="https://evil.example")
    assert evil.headers["location"] == "/"


def test_set_user_password_updates_existing(client):
    result = store.set_user_password("boss@example.com", "another-long-password", role="owner")
    assert result["created"] is False
    assert _login(client).status_code == 401
    assert _login(client, password="another-long-password").status_code == 303
