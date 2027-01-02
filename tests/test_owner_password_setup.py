"""Egasi parolni Telegram bilan kirgach oʻrnatadi; email kirishda Telegram xabari."""
import pytest
from fastapi.testclient import TestClient

from src.api import auth_service
from src.api import owner_password as op
from src.api import web_auth_store as store
from src.services.api_server import password_auth
from src.services.api_server.core import app
from src.settings import settings

JWT = "test-dedicated-jwt-secret-at-least-32-bytes-long!"
OWNER_ID = 770001011
# Sinov parollari ish vaqtida yasaladi: sir qidiruvchilar literalni kalit deb oʻylamasin.
GOOD = "a" * 14
OTHER = "b" * 14
STAFF = "c" * 14
WRONG = "d" * 14
LEGACY = "e" * 14
SETUP = op.SETUP_PATH


@pytest.fixture
def alerts(monkeypatch):
    sent = []

    async def fake_send(text):
        sent.append(text)
        return True

    monkeypatch.setattr(op, "send_owner_alert", fake_send)
    return sent


@pytest.fixture
def client(tmp_path, monkeypatch, alerts):
    monkeypatch.setattr(store, "_DB_PATH", tmp_path / "web_auth.db")
    monkeypatch.setenv("JWT_SECRET", JWT)
    monkeypatch.setenv("ALLOW_INSECURE_COOKIES", "1")
    monkeypatch.setattr(settings, "OWNER_ID", OWNER_ID, raising=False)
    store._failures.clear()
    return TestClient(app, follow_redirects=False)


def _cookie(user_id=OWNER_ID, role="owner", method=None):
    return auth_service.issue_session_jwt(
        user_id=user_id, username="boss", first_name="Boss", role=role, secret=JWT, auth_method=method,
    )


def _as(client, **kw):
    client.cookies.set("oisha_token", _cookie(**kw))
    return client


def _token(page_text):
    marker = 'name="token" value="'
    start = page_text.index(marker) + len(marker)
    return page_text[start:page_text.index('"', start)]


def _submit(client, token, email="boss@example.com", password=GOOD, confirm=None):
    return client.post(SETUP, data={
        "token": token, "email": email, "password": password,
        "confirm": password if confirm is None else confirm,
    })


def _setup(client, email="boss@example.com", password=GOOD):
    page = _as(client).get(SETUP)
    return _submit(client, _token(page.text), email=email, password=password)


def test_long_kept_owner_session_cannot_change_the_password(client, monkeypatch):
    import time

    now = time.time()
    with monkeypatch.context() as past:
        past.setattr(auth_service.time, "time", lambda: now - 13 * 3600)
        token = auth_service.issue_session_jwt(
            user_id=OWNER_ID, username="boss", first_name="Boss", role="owner", secret=JWT,
            ttl_seconds=auth_service.OWNER_SESSION_TTL_SECONDS)
    client.cookies.set("oisha_token", token)
    for res in (client.get(SETUP), _submit(client, "x")):
        assert res.status_code == 303
        assert "/telegram/login" in res.headers["location"]


def test_anonymous_is_sent_to_telegram_login(client):
    res = client.get(SETUP)
    assert res.status_code == 303
    assert res.headers["location"] == "/api/auth/telegram/login?next=" + SETUP


def test_telegram_login_returns_to_setup_page():
    from src.services.api_server.oauth import _safe_redirect_target

    assert _safe_redirect_target(SETUP) == SETUP


def test_recovery_does_not_offer_password_or_token_and_otp_returns_to_setup(client):
    page = client.get(client.get(SETUP).headers["location"])
    assert 'action="/api/auth/email/login"' not in page.text
    assert 'action="/api/auth/token/login"' not in page.text
    assert "start=login_" in page.text and "Parolni" in page.text
    assert f'name="next" value="{SETUP}"' in page.text
    code = store.issue_tg_otp_code(user_id=OWNER_ID, username="boss", first_name="Test",
                                   role="owner", next_url="/api/marketing/capi/console")
    signed = client.post("/api/auth/telegram/otp", data={"otp": code, "next": SETUP})
    assert signed.status_code == 303 and signed.headers["location"] == SETUP
    assert 'autocomplete="new-password"' in client.get(SETUP).text


def test_recovery_code_error_keeps_recovery_open(client):
    bad = client.post("/api/auth/telegram/otp", data={"otp": "wrong", "next": SETUP})
    assert bad.status_code == 400 and 'role="alert"' in bad.text
    assert 'action="/api/auth/email/login"' not in bad.text
    assert f'name="next" value="{SETUP}"' in bad.text


def test_recovery_telegram_approval_goes_back_to_setup(client):
    import re
    page = client.get(client.get(SETUP).headers["location"])
    state = re.search(r"start=login_([a-zA-Z0-9_-]+)", page.text).group(1)
    store.approve_tg_login_state(state, user_id=OWNER_ID, username="owner", first_name="Test", role="owner")
    approved = client.get("/api/auth/telegram/poll", params={"state": state})
    assert approved.json()["redirect_url"] == SETUP
    assert 'name="confirm"' in client.get(SETUP).text


def test_only_telegram_owner_sees_form(client):
    assert _as(client, user_id=123, role="seller").get(SETUP).status_code == 403
    assert _as(client, user_id=123, role="owner").get(SETUP).status_code == 403
    pwd = _as(client, method="pwd").get(SETUP)
    assert pwd.status_code == 403 and "Telegram" in pwd.text
    ok = _as(client).get(SETUP)
    assert ok.status_code == 200 and 'name="token"' in ok.text


def test_post_also_requires_telegram_owner(client):
    token = _token(_as(client).get(SETUP).text)
    _as(client, method="pwd")
    assert _submit(client, token).status_code == 403
    assert store.authenticate_email("boss@example.com", GOOD) is None


def test_setup_then_login_with_password(client, alerts):
    res = _setup(client)
    assert res.status_code == 200 and "Parol saqlandi" in res.text
    assert any("oʻrnatildi" in a for a in alerts)
    client.cookies.clear()
    login = client.post("/api/auth/email/login", data={"email": "Boss@Example.com", "password": GOOD})
    assert login.status_code == 303
    payload = auth_service.decode_session_jwt(login.cookies.get("oisha_token") or
                                              client.cookies.get("oisha_token"), JWT)
    assert payload["role"] == "owner" and payload["amr"] == "pwd"
    assert any("email va parol bilan kirildi" in a for a in alerts)


def test_password_never_stored_or_sent_plain(client, alerts):
    _setup(client)
    with store._conn() as c:
        stored = c.execute("SELECT password_hash FROM web_users").fetchone()[0]
    assert stored.startswith("bcrypt$") and GOOD not in stored
    assert all(GOOD not in a for a in alerts)


def test_token_is_single_use(client):
    token = _token(_as(client).get(SETUP).text)
    assert "Parol saqlandi" in _submit(client, token).text
    again = _submit(client, token, password=OTHER)
    assert "muddati oʻtdi" in again.text
    assert store.authenticate_email("boss@example.com", OTHER) is None


def test_token_expires(client, monkeypatch):
    token = _token(_as(client).get(SETUP).text)
    real = op.time.time
    monkeypatch.setattr(op.time, "time", lambda: real() + op.TOKEN_TTL_SECONDS + 5)
    assert "muddati oʻtdi" in _submit(client, token).text


@pytest.mark.parametrize("password,confirm,needle", [
    ("qisqa", "qisqa", "kamida"),
    (GOOD, GOOD + "x", "bir xil emas"),
    ("x" * 65, "x" * 65, "oshmasin"),
])
def test_validation_keeps_token_usable(client, password, confirm, needle):
    token = _token(_as(client).get(SETUP).text)
    bad = _submit(client, token, password=password, confirm=confirm)
    assert needle in bad.text
    assert "Parol saqlandi" in _submit(client, _token(bad.text)).text


def test_only_one_owner_email(client):
    _setup(client, email="old@example.com")
    _setup(client, email="new@example.com", password=OTHER)
    assert store.authenticate_email("old@example.com", GOOD) is None
    assert store.authenticate_email("new@example.com", OTHER)["role"] == "owner"


def test_cannot_take_another_staff_email(client):
    store.set_user_password("staff@example.com", STAFF, role="targetolog")
    res = _setup(client, email="staff@example.com")
    assert "boshqa hisobga tegishli" in res.text
    assert store.authenticate_email("staff@example.com", STAFF)["role"] == "targetolog"


def test_lockout_alerts_owner_once(client, alerts):
    _setup(client)
    alerts.clear()
    client.cookies.clear()
    for _ in range(store._EMAIL_FAIL_LIMIT):
        client.post("/api/auth/email/login", data={"email": "boss@example.com", "password": WRONG})
    blocked = client.post("/api/auth/email/login", data={"email": "boss@example.com", "password": GOOD})
    assert blocked.status_code == 429
    assert len([a for a in alerts if "bloklandi" in a]) == 1


def test_unknown_email_lockout_does_not_spam_owner(client, alerts):
    for _ in range(store._EMAIL_FAIL_LIMIT):
        client.post("/api/auth/email/login", data={"email": "x@example.com", "password": WRONG})
    assert not [a for a in alerts if "bloklandi" in a]


def test_existing_pbkdf2_accounts_still_work(client):
    with store._conn() as c:
        c.execute(
            "INSERT INTO web_users (email, name, password_hash, role, created_at) VALUES (?, ?, ?, ?, 0)",
            ("legacy@example.com", "L", store._hash_password(LEGACY), "targetolog"),
        )
        c.commit()
    assert store.authenticate_email("legacy@example.com", LEGACY) is not None


def test_alert_masks_email():
    text = op.login_alert_text("owner@example.com", "1.2.3.4", "Mozilla")
    assert "o***@example.com" in text and "owner@" not in text


def test_login_page_links_to_setup(client):
    assert SETUP in client.get("/api/auth/telegram/login").text


def test_no_alert_task_without_text():
    assert password_auth._alert(None) is None
