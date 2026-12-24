"""Sotuvchi Telegram orqali kiradi va faqat oʼz paneliga yetadi."""
import json
import secrets
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

from src.api.auth_service import issue_session_jwt
from src.api.routes import seller_panel as routes
from src.services.api_server.core import app
from src.services.core.crm.team_roster import CANONICAL_STAFF
from src.services.core.dispatcher import handlers_web_auth as web_auth

SECRET = secrets.token_hex(32)
IDS = {m.slug: m.tg_user_id for m in CANONICAL_STAFF}
ENUMS = {"sigmona": 1390507, "tetamura": 1390509, "omeganzerin": 1390511}
PANEL = "/api/seller-panel/"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", SECRET)
    monkeypatch.setattr("src.settings.settings.OWNER_ID", 1)
    monkeypatch.setattr("src.settings.settings.WHITELIST_IDS", [])
    monkeypatch.setenv(
        "OISHA_CRM_SELLER_ENUM_MAP_JSON", json.dumps({str(IDS[k]): v for k, v in ENUMS.items()})
    )


def _client(user_id, role="seller"):
    token = issue_session_jwt(user_id=user_id, username="u", first_name="U", role=role, secret=SECRET)
    return TestClient(app, cookies={"oisha_token": token})


def test_only_mapped_roster_sellers_get_role(monkeypatch):
    assert {web_auth._get_authorized_role(IDS[k]) for k in ENUMS} == {"seller"}
    assert web_auth._get_authorized_role(IDS["kappanboy"]) is None
    assert web_auth._get_authorized_role(777) is None
    # Xaritada bor, jamoa roʼyxatida yoʼq.
    monkeypatch.setenv("OISHA_CRM_SELLER_ENUM_MAP_JSON", '{"777": 5}')
    assert web_auth._get_authorized_role(777) is None
    assert web_auth._get_authorized_role(IDS["sigmona"]) is None


@pytest.mark.asyncio
async def test_otp_login_opens_panel(monkeypatch):
    msg = MagicMock()
    msg.from_user.id, msg.from_user.username, msg.from_user.first_name = IDS["sigmona"], "r", "R"
    msg.answer = AsyncMock()
    await web_auth.handle_login_otp(msg)
    code = msg.answer.call_args[0][0].split("<code>")[1][:6]
    res = TestClient(app).post("/api/auth/telegram/otp", data={"otp": code}, follow_redirects=False)
    assert (res.status_code, res.headers["location"]) == (303, PANEL)


def test_each_seller_sees_only_own_panel(monkeypatch):
    async def enums(_):
        return {"sigmon": 1390507, "tetamura": 1390509, "omeganzerin": 1390511}

    async def fail(*_):
        raise RuntimeError("offline")

    monkeypatch.setattr(routes, "_amocrm", lambda: object())
    monkeypatch.setattr(routes, "_seller_enums", enums)
    for name in ("_load_leads", "_load_airtable", "_load_calls"):
        monkeypatch.setattr(routes, name, fail)
    for slug, key in (("sigmona", "sigmon"), ("tetamura", "tetamura"), ("omeganzerin", "omeganzerin")):
        body = _client(IDS[slug]).get(f"{PANEL}data?seller=tetamura").json()
        assert [s["key"] for s in body["sellers"]] == [key]
        assert body["full"] is False
    for role in ("viewer", "targetolog"):
        assert _client(5, role).get(f"{PANEL}data").status_code == 403


@pytest.mark.parametrize("method,path", [
    ("POST", "/api/telegram/extension/send"),
    ("GET", "/api/crm/native/kanban"),
    ("POST", "/mcp/query"),
    ("GET", "/api/erp/dashboard"),
    ("GET", "/api/crm/dialer/queue"),
    ("GET", "/api/seller-panel-x"),
])
def test_seller_session_is_confined_to_panel(method, path):
    assert _client(IDS["sigmona"]).request(method, path, json={}).status_code == 401


def test_roster_override_revokes_seller(monkeypatch):
    from src.services.core.crm import team_roster

    monkeypatch.setattr(team_roster, "_read_db_overrides", lambda *_: {"sigmona": {"role": "specialist"}})
    assert web_auth._get_authorized_role(IDS["sigmona"]) is None
    assert web_auth._get_authorized_role(IDS["tetamura"]) == "seller"


def test_root_sends_seller_to_panel():
    res = _client(IDS["sigmona"]).get("/", follow_redirects=False)
    assert res.headers["location"] == PANEL


def test_active_otp_is_not_overwritten(monkeypatch):
    from src.api import web_auth_store as store

    for state in ("otp_100007", "otp_100008"):
        store.poll_tg_login_state(state)
    numbers = iter([7, 7, 8])
    monkeypatch.setattr(store.secrets, "randbelow", lambda _: next(numbers))
    assert [store.issue_tg_otp_code(i, "u", "U") for i in (1, 2)] == ["100007", "100008"]
    assert store.poll_tg_login_state("otp_100007")["user_id"] == 1
    store.poll_tg_login_state("otp_100008")


def test_seller_session_reaches_crm_console_only_for_own_leads(monkeypatch, tmp_path):
    """The CRM console is the one other place a seller session may go."""
    from src.api.routes import parallel_crm as crm

    import asyncio
    from src.services.core.crm.parallel.storage import SQLiteMirror, Store
    from src.services.core.crm.seller_field import seller_field_payload

    path = tmp_path / "synthetic-seller.sqlite"
    path.touch()
    local = Store(SQLiteMirror(path))

    async def setup():
        await local.init()
        for idx, slug in enumerate(("sigmona", "tetamura"), 1):
            fields = seller_field_payload(ENUMS[slug])
            await local.upsert("leads", {"id": idx, "custom_fields_values": fields}, 1)
            await local.enqueue(f"synthetic-{idx}", idx, str(IDS[slug]), {"seller_enum": ENUMS[slug]},
                                {"name": "Synthetic"}, actor_scope="seller:session")

    asyncio.run(setup())
    monkeypatch.setattr(crm.runtime, "get_store", AsyncMock(return_value=local))
    client = _client(IDS["sigmona"])
    res = client.get("/api/crm/parallel/snapshot")
    assert res.status_code == 200, res.text
    assert res.json()["seller_view"] is True
    assert [item["id"] for item in res.json()["leads"]] == [1]
    assert [item["id"] for item in res.json()["operations"]] == ["synthetic-1"]
    assert res.json()["operation_page"]["total"] == 1
    assert client.get("/api/crm/parallel/assets/parallel_journal.js").status_code == 200
    assert client.get("/api/crm/parallel-x").status_code == 401
