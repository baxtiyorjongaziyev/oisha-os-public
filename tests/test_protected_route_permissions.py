"""Himoyalangan har bir yoʻl aniq ruxsat eʼlon qilishi shart.

``ApiAccessMiddleware`` faqat "sessiya yaroqlimi" deb tekshiradi. Yoʻlda
``require_permissions`` boʻlmasa, ``viewer`` ham kira oladi.
"""
import json
import secrets

import pytest
from fastapi.testclient import TestClient

from src.api import auth_service
from src.api.security import is_protected_path
from src.api_server import app

API_SECRET = secrets.token_hex(32)
JWT_SECRET = secrets.token_hex(32)

# Ruxsatsiz qolishi ataylab maʼqullangan yoʻllar. Yangi yoʻl bu yerga faqat
# handler oʻz kalitini tekshirsa yoki maʼlumotsiz statik sahifa boʻlsa qoʻshiladi.
EXEMPT = {
    # Sxema hujjatlari: sessiya talab qilinadi, biznes maʼlumoti yoʻq
    "/openapi.json",
    "/docs",
    "/docs/oauth2-redirect",
    "/redoc",
    # HTML qobiqlar: maʼlumot alohida, ruxsatli yoʻllardan keladi
    "/api/simple-crm/",
    "/api/chat/",
    "/api/chat/analitika",
    "/api/chat/zayavkalar",
    "/api/chat/sozlamalar",
    "/api/chat/instagram-oqimlar",  # HTML qobiq; maʼlumot API ruxsat bilan
    # Handler ichida oʻz kaliti/imzosi tekshiriladi
    "/api/leads",
    "/api/twenty/calls",
    "/api/callmaster/webhook",
    "/api/attendance/auto/wifi",
    # Kalit faqat FIREFLIES_WEBHOOK_SECRET sozlanganda tekshiriladi
    "/api/integrations/fireflies/webhook",
}

# (metod, yoʻl): 403 handler ishga tushmasdan oldin qaytadi
LOCKED = [
    ("POST", "/api/telegram/extension/send"),
    ("GET", "/api/crm/native/pipelines"),
    ("GET", "/api/crm/native/kanban"),
    ("POST", "/api/crm/native/deal"),
    ("GET", "/api/crm/native/deal/1"),
    ("PATCH", "/api/crm/native/deal/1"),
    ("POST", "/api/crm/native/deal/1/task"),
    ("POST", "/api/crm/native/task/1/complete"),
    ("GET", "/api/crm/native/deal/1/timeline"),
    ("POST", "/api/crm/native/deal/1/note"),
    ("POST", "/api/crm/native/deal/1/surgical-mission"),
    ("POST", "/api/crm/native/intake"),
    ("POST", "/mcp/query?query=x"),
    ("POST", "/mcp/tool/get_kassa"),
    ("POST", "/api/ai/analyze-conversation"),
    ("GET", "/api/ai/metasell-dashboard"),
    ("GET", "/api/ai/coach/daily-report"),
    ("GET", "/api/ai/coach/ideal-script"),
    ("GET", "/api/ai/coach/playbook-suggestions"),
    ("GET", "/api/ai/conversion/trend"),
    ("GET", "/api/ai/conversion/volume"),
    ("GET", "/api/ai/deal-hygiene"),
    ("POST", "/api/ai/deal-hygiene/apply"),
    ("POST", "/api/ai/process-call"),
    ("POST", "/api/ai/lead-classifier/tag"),
    ("POST", "/api/amocrm-refresh"),
    ("POST", "/api/amocrm-call-analysis/run"),
    ("GET", "/api/amocrm-call-analysis/status"),
    ("GET", "/api/chat/lookup/998901112233"),
    ("GET", "/api/chat/history/1"),
    ("GET", "/v1/models"),
    ("POST", "/v1/chat/completions"),
    ("GET", "/api/auth/airtable/status"),
]


def _declares_permission(dependant) -> bool:
    if dependant is None:
        return False
    return bool(getattr(dependant.call, "__oisha_permissions__", ())) or any(
        _declares_permission(child) for child in dependant.dependencies
    )


def _walk(routes, prefix="", inherited=False):
    """FastAPI >= 0.130 include_router ni lazy oʻram qiladi: ichiga ham kiramiz."""
    for route in routes:
        inner = getattr(route, "original_router", None)
        if inner is not None:
            context = getattr(route, "include_context", None)
            deps = getattr(context, "dependencies", None) or []
            guarded = inherited or any(
                getattr(d.dependency, "__oisha_permissions__", ()) for d in deps
            )
            yield from _walk(inner.routes, prefix + (getattr(context, "prefix", "") or ""), guarded)
        elif getattr(route, "path", None) is not None:
            yield prefix + route.path, inherited or _declares_permission(getattr(route, "dependant", None))


def test_every_protected_route_declares_permission_or_is_exempt():
    routes = list(_walk(app.routes))
    assert len(routes) > 300, "Yoʻllar toʻliq sanalmadi"
    open_paths = {path for path, guarded in routes if is_protected_path(path) and not guarded}
    assert open_paths - EXEMPT == set(), "require_permissions qoʻshing"
    assert EXEMPT - open_paths == set(), "EXEMPT eskirgan yozuvni olib tashlang"


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setenv("OISHA_API_SECRET", API_SECRET)
    monkeypatch.setenv("JWT_SECRET", JWT_SECRET)
    monkeypatch.setenv(
        "OISHA_SERVICE_TOKENS_JSON",
        json.dumps({
            "lead-reader": {"subject": "svc", "scopes": ["lead:read:all"]},
            "no-scope": {"subject": "svc2", "scopes": []},
        }),
    )
    return TestClient(app, raise_server_exceptions=False)


def _session(role):
    token = auth_service.issue_session_jwt(
        user_id=777, username="u", first_name="U", role=role, secret=JWT_SECRET
    )
    return {"Cookie": f"oisha_token={token}"}


@pytest.mark.parametrize("method,path", LOCKED)
def test_viewer_gets_403(client, method, path):
    assert client.request(method, path, headers=_session("viewer"), json={}).status_code == 403


@pytest.mark.parametrize("method,path", [
    ("POST", "/api/telegram/extension/send"),
    ("PATCH", "/api/crm/native/deal/1"),
    ("POST", "/mcp/query?query=x"),
    ("POST", "/v1/chat/completions"),
    ("POST", "/api/ai/deal-hygiene/apply"),
])
def test_targetolog_cannot_write_or_read_finance(client, method, path):
    assert client.request(method, path, headers=_session("targetolog"), json={}).status_code == 403


@pytest.mark.parametrize("headers", [
    {"Authorization": f"Bearer {API_SECRET}"},
    "owner",
])
def test_owner_and_api_secret_pass(client, headers):
    headers = _session("owner") if headers == "owner" else headers
    assert client.get("/v1/models", headers=headers).status_code == 200
    assert client.get("/api/crm/native/pipelines", headers=headers).status_code == 200
    # Boʻsh body: ruxsatdan oʻtadi, lekin hech narsa yuborilmaydi
    sent = client.post("/api/telegram/extension/send", headers=headers, json={})
    assert sent.json() == {"success": False, "error": "chat_id and text required"}
    assert client.post("/v1/chat/completions", headers=headers, json={}).status_code == 400


def test_service_token_needs_matching_scope(client):
    path = "/api/crm/native/pipelines"
    assert client.get(path, headers={"Authorization": "Bearer lead-reader"}).status_code == 200
    assert client.get(path, headers={"Authorization": "Bearer no-scope"}).status_code == 403


def test_worker_bearer_still_reaches_call_analysis(client, monkeypatch):
    from unittest.mock import AsyncMock

    from src.api.routes import amocrm_integration
    from src.api.routes.state import api_state

    monkeypatch.setattr(amocrm_integration.settings, "AMOCRM_CRON_SECRET", None, raising=False)
    monkeypatch.setattr(api_state, "db_instance", object(), raising=False)
    monkeypatch.setattr(api_state, "_call_backfill_task", None, raising=False)
    monkeypatch.setattr(
        amocrm_integration, "_run_amocrm_call_backfill", AsyncMock(return_value={"ok": True})
    )
    res = client.post(
        "/api/amocrm-call-analysis/run?wait=true&limit=1",
        headers={"Authorization": f"Bearer {API_SECRET}"},
    )
    assert res.status_code == 200 and res.json()["ok"] is True


@pytest.mark.parametrize("db_role,employee,whitelist,expected", [
    ("client", None, [], 403),
    (None, None, [], 403),
    ("user", None, [], 403),
    ("client", {"id": 1}, [], 307),
    ("client", None, [777], 307),
    ("targetolog", None, [], 307),
])
def test_telegram_callback_rejects_strangers(client, monkeypatch, db_role, employee, whitelist, expected):
    from unittest.mock import AsyncMock, MagicMock

    from src.services.api_server import oauth
    from src.services.core.attendance import repo

    monkeypatch.setattr(auth_service, "verify_telegram_hash", lambda *a, **k: True)
    monkeypatch.setattr(auth_service, "is_auth_date_fresh", lambda *a, **k: True)
    db = MagicMock()
    db.users.upsert_user = AsyncMock()
    db.users.get_user = AsyncMock(return_value={"role": db_role})
    monkeypatch.setattr(oauth, "get_db", lambda: db)
    monkeypatch.setattr(oauth.settings, "OWNER_ID", 1, raising=False)
    monkeypatch.setattr(oauth.settings, "WHITELIST_IDS", whitelist, raising=False)
    monkeypatch.setattr(repo, "employee_by_telegram", AsyncMock(return_value=employee))
    res = client.get(
        "/api/auth/telegram/callback",
        params={"id": 777, "first_name": "T", "hash": "x", "auth_date": 1},
        follow_redirects=False,
    )
    assert res.status_code == expected
    assert ("oisha_token=" in res.headers.get("set-cookie", "")) is (expected == 307)
    # Rad etilgan odam bazaga yozilmaydi
    assert db.users.upsert_user.await_count == (1 if expected == 307 else 0)
    if expected == 307:
        # Cookie himoyalangan yoʻllarda haqiqatan taniladi ("client" roli viewer boʻladi)
        cookie = {"Cookie": f"oisha_token={res.cookies['oisha_token']}"}
        assert client.get("/openapi.json", headers=cookie).status_code == 200


@pytest.mark.parametrize("path", [
    "/api/leads",
    "/api/twenty/calls",
    "/api/callmaster/webhook",
    "/api/attendance/auto/wifi",
])
def test_key_guarded_exempt_routes_reject_session_without_key(client, path):
    # Body toʻliq: 422 emas, aynan kalit tekshiruvi javob berishi kerak
    body = {
        "name": "T", "phone": "998900000000", "call_id": "c1",
        "direction": "in", "duration": 1, "event": "join",
    }
    res = client.post(path, headers=_session("viewer"), json=body)
    assert res.status_code in {401, 403, 503}, res.text
