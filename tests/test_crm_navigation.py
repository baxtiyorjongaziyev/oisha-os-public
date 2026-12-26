"""Isolated browser navigation. No live login, customer or Telegram interaction."""
from __future__ import annotations

import secrets
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient

from src.api.crm.navigation import BOARD, CALLBACKS
from src.services.api_server import oauth
from src.services.api_server import telegram_seamless_auth as seamless
from src.services.api_server.core import app
from src.services.core.crm.parallel import runtime
from src.services.core.leads import callback_receipts

BROWSER = {"Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
           "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"}
LOGIN = "/api/auth/telegram/login"
PANEL = "/api/seller-panel/"


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("JWT_SECRET", secrets.token_hex(32))
    monkeypatch.setattr(seamless, "create_tg_login_state", Mock(return_value="synthetic"))
    monkeypatch.setattr(seamless, "poll_tg_login_state", Mock(return_value=None))
    monkeypatch.setattr(runtime, "get_store", AsyncMock(side_effect=AssertionError("No mirror access")))
    monkeypatch.setattr(callback_receipts, "_DB_PATH", tmp_path / "missing.db")
    return TestClient(app, base_url="https://testserver", follow_redirects=False)


@pytest.mark.parametrize("path", [BOARD, CALLBACKS])
def test_direct_open_returns_owner_to_requested_private_page(client, path):
    page = client.get(path + "?before=8&next=outside", headers=BROWSER)
    assert page.status_code == 303 and page.headers["location"] == LOGIN + "?next=" + path
    assert page.headers["cache-control"] == "no-store"
    assert page.headers["referrer-policy"] == "no-referrer"
    login = client.get(page.headers["location"], headers=BROWSER)
    assert login.status_code == 200 and f'name="next" value="{path}"' in login.text
    seamless.create_tg_login_state.assert_called_once_with(next_url=path, ttl=600)
    seamless.poll_tg_login_state.return_value = {
        "status": "approved", "role": "owner", "user_id": 100, "next_url": path,
    }
    logged_in = client.get("/api/auth/telegram/poll", params={"state": "synthetic", "next": PANEL})
    assert logged_in.json()["redirect_url"] == path
    actual = client.get(path, headers=BROWSER)
    assert actual.status_code == 200 and "Saytdan qoʻngʻiroq soʻrovlari" in actual.text
    assert actual.headers["cache-control"] == "no-store"
    runtime.get_store.assert_not_awaited()


def test_short_crm_address_opens_the_board(client):
    short = client.get("https://crm.example.test/", headers=BROWSER)
    assert short.status_code == 307 and short.headers["location"] == BOARD
    board = client.get("https://crm.example.test" + BOARD, headers=BROWSER)
    assert board.headers["location"] == LOGIN + "?next=" + BOARD
    usual = client.get("https://oisha.example.test/", headers=BROWSER)
    assert usual.headers["location"] == LOGIN


@pytest.mark.parametrize("path", ["/sotuv", "/sotuv/", "/crm", "/crm/", "/dialer", "/dialer/", "/api/simple-crm/"])
def test_old_crm_addresses_open_the_board(client, path):
    old = client.get(path, headers=BROWSER)
    assert old.status_code == 307 and old.headers["location"] == BOARD


def test_removed_crm_services_do_not_answer(client):
    for path in ("/api/crm/dialer/auth/login", "/api/crm/dialer/incoming-call",
                 "/api/moizvonki/webhook", "/api/twenty/calls", "/api/simple-crm/leads"):
        assert client.post(path, json={}).status_code in (401, 404), path


@pytest.mark.parametrize("method,path,headers", [
    ("GET", BOARD, {}),
    ("GET", CALLBACKS, {"Accept": "application/json"}),
    ("GET", BOARD, {**BROWSER, "Authorization": "Bearer synthetic"}),
    ("GET", CALLBACKS, {**BROWSER, "Sec-Fetch-Mode": "cors"}),
    ("GET", BOARD, {**BROWSER, "Sec-Fetch-Dest": "iframe"}),
    ("GET", "/api/crm/parallel/snapshot", BROWSER),
    ("GET", "/api/crm/parallel/assets/parallel_crm.css", BROWSER),
    ("GET", BOARD + "/data", BROWSER),
    ("POST", CALLBACKS, BROWSER),
    ("HEAD", BOARD, BROWSER),
])
def test_non_browser_requests_stay_closed(client, method, path, headers):
    reply = client.request(method, path, headers=headers)
    assert reply.status_code == 401 and "location" not in reply.headers
    seamless.create_tg_login_state.assert_not_called()


@pytest.mark.parametrize("path", [BOARD + "?next=/", CALLBACKS + "/extra", "//example.invalid", "/api/crm/parallel"])
def test_only_exact_internal_pages_can_be_login_targets(path):
    assert oauth._safe_login_next(path) == ""
    assert oauth._safe_redirect_target(path) == "/"


@pytest.mark.parametrize("role,wanted,expected", [
    ("owner", CALLBACKS, CALLBACKS),
    ("owner", BOARD, BOARD),
    ("seller", BOARD, BOARD),
    ("seller", CALLBACKS, PANEL),
    ("seller", "//example.invalid", PANEL),
    ("viewer", BOARD, PANEL),
])
def test_otp_destination_respects_page_scope_and_preserves_fallback(client, role, wanted, expected):
    seamless.poll_tg_login_state.return_value = {
        "status": "approved", "user_id": 42, "role": role, "next_url": PANEL,
    }
    response = client.post("/api/auth/telegram/otp", data={"otp": "123456", "next": wanted})
    assert response.status_code == 303 and response.headers["location"] == expected
    if role != "owner":
        assert client.get(CALLBACKS, headers=BROWSER).status_code == 403
    if role == "seller":
        page = client.get(BOARD, headers=BROWSER)
        assert page.status_code == 200 and CALLBACKS not in page.text
