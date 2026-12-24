"""Synthetic requests only. No external client, storage or production credential."""

from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api import security
from src.api.rbac import Principal, Role
from src.api.routes import website_storage as route

URL = "/api/website/storage"
PING = {"action": "health.ping", "args": []}


@pytest.fixture
def client(monkeypatch):
    app = FastAPI()
    app.include_router(route.router)
    run = Mock(return_value={"rows": [{"ok": 1}], "rowsAffected": 0})
    monkeypatch.setattr(route.website_storage, "run", run)
    monkeypatch.setattr(security, "authorize_connection", lambda _: Principal("api-secret", Role.OWNER, "bearer"))
    with TestClient(app) as http:
        yield http, run


@pytest.mark.parametrize("principal", [
    Principal("website-leads", Role.SERVICE, "bearer"),
    Principal("unrelated", Role.SERVICE, "bearer", frozenset({"website:storage"})),
    Principal("jonbranding-web", Role.SERVICE, "bearer"),
    Principal("api-secret", Role.OWNER, "session"),
    Principal("staff", Role.ADMIN, "bearer"),
])
def test_restricted_to_server_credentials(client, monkeypatch, principal):
    http, run = client
    monkeypatch.setattr(security, "authorize_connection", lambda _: principal)
    assert http.post(URL, json=PING).status_code == 403
    run.assert_not_called()


def test_dispatch_fixed_action_and_reject_invalid_payload(client, monkeypatch):
    http, run = client
    resp = http.post(URL, json=PING)
    assert resp.status_code == 200 and "no-store" in resp.headers["cache-control"]
    run.assert_called_once_with("health.ping", [])
    run.reset_mock()
    assert http.post(URL, content=b"").status_code == 415
    assert http.post(URL, json={**PING, "sql": "SELECT 1"}).status_code == 400
    assert http.post(URL, json={"action": [], "args": []}).status_code == 400
    assert http.post(URL, json={**PING, "args": ["x" * 140000]}).status_code == 413
    run.assert_not_called()
    service = Principal("jonbranding-web", Role.SERVICE, "bearer", frozenset({"website:storage"}))
    monkeypatch.setattr(security, "authorize_connection", lambda _: service)
    assert http.post(URL, json=PING).status_code == 200


@pytest.mark.parametrize(("error", "code"), [(ValueError, 400), (RuntimeError, 503)])
def test_opaque_errors(client, error, code):
    http, run = client
    run.side_effect = error("synthetic-private-marker")
    resp = http.post(URL, json=PING)
    assert resp.status_code == code
    assert "synthetic-private-marker" not in resp.text


def test_unauthenticated_caller_rejected_before_body(client, monkeypatch):
    http, run = client
    monkeypatch.setattr(security, "authorize_connection", lambda _: None)
    assert http.post(URL, content=b"").status_code == 401
    run.assert_not_called()
