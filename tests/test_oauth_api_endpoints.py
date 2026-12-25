import pytest
from fastapi.testclient import TestClient

from src.services.api_server.core import app
from src.services.api_server.oauth import _OAuthSessionStore


@pytest.fixture
def client():
    return TestClient(app)


@pytest.mark.asyncio
async def test_oauth_session_store():
    store = _OAuthSessionStore()
    await store.set("state_123", "verifier_abc", ttl=10)
    val = await store.get("state_123")
    assert val == "verifier_abc"

    await store.delete("state_123")
    assert await store.get("state_123") is None


def test_airtable_login_redirect(client, monkeypatch):
    monkeypatch.setenv("AIRTABLE_CLIENT_ID", "test_client_id")
    res = client.get("/api/auth/airtable/login", follow_redirects=False)
    assert res.status_code == 307
    location = res.headers.get("location", "")
    assert "airtable.com/oauth2/v1/authorize" in location
    assert "client_id=test_client_id" in location
    assert "code_challenge=" in location
    assert "state=" in location


def test_airtable_callback_missing_state(client):
    res = client.get("/api/auth/airtable/callback?code=some_code", follow_redirects=False)
    assert res.status_code == 400


def test_airtable_callback_invalid_state(client):
    res = client.get("/api/auth/airtable/callback?code=some_code&state=non_existent_state", follow_redirects=False)
    assert res.status_code == 400


def test_telegram_login_page(client):
    res = client.get("/api/auth/telegram/login")
    assert res.status_code == 200
    assert "text/html" in res.headers.get("content-type", "")


def test_telegram_callback_fails_without_strong_jwt_secret(client, monkeypatch):
    from unittest.mock import MagicMock, AsyncMock
    from src.api import auth_service

    monkeypatch.setattr(auth_service, "verify_telegram_hash", lambda *args, **kwargs: True)
    monkeypatch.setattr(auth_service, "is_auth_date_fresh", lambda *args, **kwargs: True)
    monkeypatch.delenv("JWT_SECRET", raising=False)

    mock_db = MagicMock()
    mock_db.users.upsert_user = AsyncMock()
    mock_db.users.get_user = AsyncMock(return_value={"role": "client"})
    monkeypatch.setattr("src.services.api_server.oauth.get_db", lambda: mock_db)

    params = {
        "id": "12345",
        "first_name": "Test",
        "username": "tester",
        "auth_date": "1700000000",
        "hash": "validhash",
    }
    res = client.get("/api/auth/telegram/callback", params=params)
    assert res.status_code == 503
    assert "JWT_SECRET" in res.json().get("detail", "")


def test_telegram_callback_success_with_strong_jwt_secret(client, monkeypatch):
    from unittest.mock import MagicMock, AsyncMock
    from src.api import auth_service

    monkeypatch.setattr(auth_service, "verify_telegram_hash", lambda *args, **kwargs: True)
    monkeypatch.setattr(auth_service, "is_auth_date_fresh", lambda *args, **kwargs: True)
    monkeypatch.setenv("JWT_SECRET", "test-dedicated-jwt-secret-at-least-32-bytes-long!")

    mock_db = MagicMock()
    mock_db.users.upsert_user = AsyncMock()
    mock_db.users.get_user = AsyncMock(return_value={"role": "viewer"})
    monkeypatch.setattr("src.services.api_server.oauth.get_db", lambda: mock_db)

    params = {
        "id": "12345",
        "first_name": "Test",
        "username": "tester",
        "auth_date": "1700000000",
        "hash": "validhash",
    }
    res = client.get("/api/auth/telegram/callback", params=params, follow_redirects=False)
    assert res.status_code == 307
    cookie = res.headers.get("set-cookie", "")
    assert "oisha_token=" in cookie
    assert "Max-Age=" in cookie or "max-age=" in cookie.lower()


def test_telegram_login_redirect_sanitization(client):
    # Valid next in whitelist
    res = client.get("/api/auth/telegram/login?next=/api/marketing/capi/console")
    assert res.status_code == 200
    assert 'data-auth-url="/api/auth/telegram/callback?next=/api/marketing/capi/console"' in res.text

    # Malicious next not in whitelist
    res_bad = client.get('/api/auth/telegram/login?next=https://evil.com"><script>alert(1)</script>')
    assert res_bad.status_code == 200
    assert 'data-auth-url="/api/auth/telegram/callback"' in res_bad.text
    assert "<script>alert(1)</script>" not in res_bad.text


def test_telegram_callback_redirect_sanitization(client, monkeypatch):
    from unittest.mock import MagicMock, AsyncMock
    from src.api import auth_service

    monkeypatch.setattr(auth_service, "verify_telegram_hash", lambda *args, **kwargs: True)
    monkeypatch.setattr(auth_service, "is_auth_date_fresh", lambda *args, **kwargs: True)
    monkeypatch.setenv("JWT_SECRET", "test-dedicated-jwt-secret-at-least-32-bytes-long!")

    mock_db = MagicMock()
    mock_db.users.upsert_user = AsyncMock()
    mock_db.users.get_user = AsyncMock(return_value={"role": "viewer"})
    monkeypatch.setattr("src.services.api_server.oauth.get_db", lambda: mock_db)

    params = {
        "id": "12345",
        "first_name": "Test",
        "username": "tester",
        "auth_date": "1700000000",
        "hash": "validhash",
        "next": "/api/marketing/capi/console",
    }
    # Whitelisted next
    res = client.get("/api/auth/telegram/callback", params=params, follow_redirects=False)
    assert res.status_code == 307
    assert res.headers.get("location") == "/api/marketing/capi/console"

    # Malicious next not in whitelist
    params["next"] = "https://attacker.com/steal"
    res_malicious = client.get("/api/auth/telegram/callback", params=params, follow_redirects=False)
    assert res_malicious.status_code == 307
    assert res_malicious.headers.get("location") == "/"


def test_token_login_success(client, monkeypatch):
    monkeypatch.setenv("OISHA_API_SECRET", "super-secret-api-key-12345678901234567890")
    monkeypatch.setenv("JWT_SECRET", "test-dedicated-jwt-secret-at-least-32-bytes-long!")
    res = client.post(
        "/api/auth/token/login",
        data={"token": "super-secret-api-key-12345678901234567890", "next": "/api/marketing/capi/console"},
        follow_redirects=False,
    )
    assert res.status_code == 303
    assert res.headers.get("location") == "/api/marketing/capi/console"
    assert "oisha_token=" in res.headers.get("set-cookie", "")


def test_token_login_invalid(client, monkeypatch):
    monkeypatch.setenv("OISHA_API_SECRET", "super-secret-api-key-12345678901234567890")
    monkeypatch.setenv("JWT_SECRET", "test-dedicated-jwt-secret-at-least-32-bytes-long!")
    res = client.post(
        "/api/auth/token/login",
        data={"token": "wrong-token"},
        follow_redirects=False,
    )
    assert res.status_code == 401


# A valid cookie must survive reopening the login bookmark without a new login.
_SESSION_TEST_KEY = "synthetic-remember-session-test-key-32-bytes-minimum"


def _remembered_cookie(monkeypatch, **claims):
    import time
    import jwt
    from src.api.auth_service import SESSION_TTL_SECONDS

    monkeypatch.setenv("JWT_SECRET", _SESSION_TEST_KEY)
    now = int(time.time())
    payload = {"sub": "12345", "role": "owner", "iat": now - 10,
               "exp": now - 10 + SESSION_TTL_SECONDS}
    payload.update(claims)
    return jwt.encode(payload, _SESSION_TEST_KEY, algorithm="HS256")


@pytest.mark.parametrize("target", ["/", "/api/crm/parallel/console", "/api/marketing/capi/console"])
def test_valid_browser_session_reuses_cookie(client, monkeypatch, target):
    client.cookies.set("oisha_token", _remembered_cookie(monkeypatch))
    res = client.get("/api/auth/telegram/login", params={"next": target}, follow_redirects=False)
    assert res.status_code == 303
    assert res.headers["location"] == target
    assert res.headers["cache-control"] == "no-store"
    assert "set-cookie" not in res.headers  # no silent session extension


@pytest.mark.parametrize("kind", ["expired", "tampered", "missing-exp", "overlong", "unsupported-role", "future-iat"])
def test_invalid_session_requires_fresh_login(client, monkeypatch, kind):
    import time
    import jwt

    now = int(time.time())
    token = _remembered_cookie(monkeypatch)
    if kind == "expired":
        token = _remembered_cookie(monkeypatch, iat=now - 120, exp=now - 1)
    elif kind == "tampered":
        token = jwt.encode({"sub": "12345", "role": "owner", "iat": now, "exp": now + 60}, "a-different-signing-key-with-at-least-32-bytes", algorithm="HS256")
    elif kind == "missing-exp":
        token = jwt.encode({"sub": "12345", "role": "owner", "iat": now}, _SESSION_TEST_KEY, algorithm="HS256")
    elif kind == "overlong":
        token = _remembered_cookie(monkeypatch, exp=now + 86400)
    elif kind == "unsupported-role":
        token = _remembered_cookie(monkeypatch, role="service")
    elif kind == "future-iat":
        token = _remembered_cookie(monkeypatch, iat=now + 60)
    client.cookies.set("oisha_token", token)
    res = client.get("/api/auth/telegram/login", follow_redirects=False)
    assert res.status_code == 200
    assert "text/html" in res.headers["content-type"]
    assert res.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("claims, resumed", [
    ({}, True), ({"sub": "777"}, False), ({"role": "admin"}, False), ({"amr": "pwd"}, False),
])
def test_only_the_owner_telegram_session_lasts_thirty_days(client, monkeypatch, claims, resumed):
    import time
    from src.api import auth_service
    from src.settings import settings

    monkeypatch.setattr(settings, "OWNER_ID", 12345, raising=False)
    issued = int(time.time()) - 20 * 86400
    client.cookies.set("oisha_token", _remembered_cookie(
        monkeypatch, iat=issued, exp=issued + auth_service.OWNER_SESSION_TTL_SECONDS, **claims))
    res = client.get("/api/auth/telegram/login", follow_redirects=False)
    assert res.status_code == (303 if resumed else 200)


@pytest.mark.parametrize("params", [
    {"reauth": "true"}, {"next": "/api/auth/password/setup"}, {"next": "/api/attendance/app"},
    {"next": "/api/attendance/app/admin"}, {"next": "/api/connect/app"},
])
def test_sensitive_or_explicit_reauth_still_requires_login(client, monkeypatch, params):
    client.cookies.set("oisha_token", _remembered_cookie(monkeypatch, amr="pwd"))
    res = client.get("/api/auth/telegram/login", params=params, follow_redirects=False)
    assert res.status_code == 200
    assert "text/html" in res.headers["content-type"]


def test_reused_session_cannot_redirect_to_external_site(client, monkeypatch):
    client.cookies.set("oisha_token", _remembered_cookie(monkeypatch))
    res = client.get("/api/auth/telegram/login", params={"next": "https://evil.example"}, follow_redirects=False)
    assert res.status_code == 303
    assert res.headers["location"] == "/"


def test_seller_scope_is_not_extended_by_session_resume(client, monkeypatch):
    client.cookies.set("oisha_token", _remembered_cookie(monkeypatch, role="seller", path_prefix="/api/seller-panel,/api/crm/parallel"))
    allowed = client.get("/api/auth/telegram/login", params={"next": "/api/crm/parallel/console"}, follow_redirects=False)
    assert allowed.status_code == 303
    denied = client.get("/api/auth/telegram/login", params={"next": "/api/marketing/capi/console"}, follow_redirects=False)
    assert denied.status_code == 200


@pytest.mark.parametrize("header", ["X-Oisha-Authenticated-User", "Authorization"])
def test_other_identity_never_loops_back(client, monkeypatch, header):
    client.cookies.set("oisha_token", _remembered_cookie(monkeypatch))
    res = client.get(
        "/api/auth/telegram/login", params={"next": "/api/marketing/capi/console"},
        headers={header: "unknown"}, follow_redirects=False,
    )
    assert res.status_code == 200


@pytest.mark.parametrize("role", ["owner", "seller"])
def test_dashboard_accepts_the_reused_session(client, monkeypatch, role):
    """Login -> page must end on a page, not return to login."""
    client.cookies.set("oisha_token", _remembered_cookie(monkeypatch, role=role))
    url = "/api/auth/telegram/login"
    for _ in range(4):
        res = client.get(url, follow_redirects=False)
        if res.status_code == 200:
            break
        url = res.headers["location"]
    assert res.status_code == 200 and "telegram/login" not in url
