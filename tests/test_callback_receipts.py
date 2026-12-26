"""Synthetic callbacks only. No network calls, customer data or production DB."""
from concurrent.futures import ThreadPoolExecutor
import os
import sqlite3
import stat
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from src.api import security
from src.api.rbac import Principal, Role
from src.api.routes import callback_widget
from src.api.crm.routes import parallel_crm
from src.services.core.crm.amocrm.phone_lookup import AmbiguousPhone
from src.services.core.crm.parallel import runtime
from src.services.core.leads import callback_receipts as receipts, callback_request as cb, lead_source

PHONE = "+998000000001"
BASE = "/api/crm/parallel"
ENTRY = "/api/callback-request"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(receipts, "_DB_PATH", tmp_path / "synthetic.db")
    monkeypatch.setattr(lead_source, "_DB_PATH", tmp_path / "visits.db")
    monkeypatch.delenv("OISHA_CRM_CALLBACK_RECEIPTS", raising=False)
    monkeypatch.setenv(cb.ENABLED_ENV, "1")
    monkeypatch.setattr(cb, "_send_alert", AsyncMock(return_value=False))
    monkeypatch.setattr(cb, "_get_amocrm", Mock(side_effect=AssertionError("no network")))
    callback_widget.limiter.reset()


@pytest.fixture
def browser(monkeypatch):
    who = [Principal("synthetic", Role.OWNER, "session")]
    monkeypatch.setattr(security, "authorize_connection", lambda request: who[0])
    monkeypatch.setattr(runtime, "get_store", AsyncMock(side_effect=AssertionError("no Turso")))
    app = FastAPI()
    app.state.limiter = callback_widget.limiter
    app.include_router(callback_widget.router)
    app.include_router(parallel_crm.router)
    return TestClient(app), who


def test_atomic_reservation_for_normalized_phone_across_connections():
    assert receipts.review() is None and not receipts._DB_PATH.exists()
    with ThreadPoolExecutor(max_workers=8) as pool:
        claims = list(pool.map(lambda _: receipts.receive("Synthetic", PHONE, {}), range(20)))
    assert sum(bool(k) for k in claims) == 1
    assert len(receipts.review()["items"]) == 1
    if os.name == "posix":
        assert stat.S_IMODE(receipts._DB_PATH.stat().st_mode) == 0o600


def test_same_number_different_name_is_retained_without_publishing_twice(browser, monkeypatch):
    client, _ = browser
    queued = []

    def enqueue(task):
        assert receipts.review()["items"][0]["phone"] == PHONE
        queued.append(1)
        task.close()

    monkeypatch.setattr(callback_widget, "_spawn", enqueue)
    replies = [client.post(ENTRY, json={"phone": PHONE, "name": name})
               for name in ("Synthetic", " Synthetic ", "Another name")]
    assert all(r.status_code == 202 and r.json() == {"status": "accepted"} for r in replies)
    assert queued == [1]
    items = receipts.review()["items"]
    assert [i["state"] for i in items] == ["overlap", "pending"]
    assert [i["name"] for i in items] == ["Another name", "Synthetic"]


def test_disk_failure_cannot_claim_acceptance_or_block_retry(browser, monkeypatch, tmp_path, caplog):
    client, _ = browser
    initial_mode = tmp_path.stat().st_mode
    spawn = Mock(side_effect=lambda task: task.close())
    monkeypatch.setattr(callback_widget, "_spawn", spawn)
    with monkeypatch.context() as m:
        m.setattr(receipts, "_DB_PATH", tmp_path)
        reply = client.post(ENTRY, json={"phone": PHONE})
        assert reply.status_code == 503 and PHONE not in reply.text
        spawn.assert_not_called()
    assert tmp_path.stat().st_mode == initial_mode
    assert PHONE not in caplog.text
    assert client.post(ENTRY, json={"phone": PHONE}).status_code == 202
    spawn.assert_called_once()


def test_unavailable_dispatch_keeps_original_pending_for_review(browser, monkeypatch):
    client, _ = browser
    monkeypatch.setattr(callback_widget, "_spawn", Mock(side_effect=RuntimeError("shutting down")))
    at = [1000]
    monkeypatch.setattr(receipts, "time", SimpleNamespace(time=lambda: at[0]))
    assert client.post(ENTRY, json={"phone": PHONE}).status_code == 202
    at[0] += 180
    assert receipts.review()["items"][0]["state"] == "unknown"
    assert client.post(ENTRY, json={"phone": PHONE}).status_code == 202
    callback_widget._spawn.assert_called_once()


@pytest.mark.parametrize("raw", ["+998000000001 abc", "999+123456", "998000 000 001 / 2"])
def test_invalid_numbers_and_honeypots_never_enter_storage(browser, raw):
    client, _ = browser
    assert client.post(ENTRY, json={"phone": raw}).status_code == 422
    assert client.post(ENTRY, json={"phone": PHONE, "website": "bot"}).status_code == 202
    assert receipts.review() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("result,expected", [
    ({"lead_id": 1, "task": False}, "task_unknown"),
    ({"lead_id": None, "alert": True}, "unknown"),
    ({"lead_id": True, "task": True}, "unknown"),
    ({"hold": "ambiguous_phone"}, "ambiguous"),
    (TimeoutError("unconfirmed"), "unknown"),
])
async def test_unverified_outcomes_survive_without_automatic_replay(monkeypatch, result, expected):
    key = receipts.receive("Synthetic", PHONE, {})
    fn = AsyncMock(side_effect=result) if isinstance(result, Exception) else AsyncMock(return_value=result)
    monkeypatch.setattr(cb, "handle_callback_request", fn)
    await callback_widget._dispatch(key, "Synthetic", PHONE, {})
    row = receipts.review()["items"][0]
    assert row["state"] == expected and row["phone"] == PHONE
    assert receipts.receive("Synthetic", PHONE, {}) is None
    with pytest.raises(RuntimeError):
        receipts.record_result(key, {"lead_id": 1, "task": True})
    fn.assert_awaited_once()


@pytest.mark.asyncio
async def test_interrupt_never_replays_even_if_result_write_fails(monkeypatch):
    key = receipts.receive("Synthetic", PHONE, {})
    monkeypatch.setattr(cb, "handle_callback_request", AsyncMock(return_value={"lead_id": 5, "task": True}))
    monkeypatch.setattr(receipts, "record_result", Mock(side_effect=sqlite3.OperationalError))
    await callback_widget._dispatch(key, "Synthetic", PHONE, {})
    assert receipts.review()["items"][0]["state"] == "pending"
    assert receipts.receive("Synthetic", PHONE, {}) is None
    cb.handle_callback_request.assert_awaited_once()


def test_confirmed_details_removed_tracking_not_persisted_and_dedup_retained():
    key = receipts.receive("Synthetic", PHONE, {"fbclid": "private-click", "page_url": "private-page"})
    assert receipts.review()["items"][0]["source"] == "Reklama"
    assert b"private-" not in receipts._DB_PATH.read_bytes()
    receipts.record_result(key, {"lead_id": 99, "task": True})
    assert not receipts.review()["items"]
    assert PHONE.encode() not in receipts._DB_PATH.read_bytes()
    assert b"Synthetic" not in receipts._DB_PATH.read_bytes()
    assert receipts.receive("Synthetic", PHONE, {}) is None
    assert receipts.receive("Another", PHONE, {}) is None
    assert receipts.review()["items"][0]["state"] == "overlap"


def test_owner_only_review_works_during_mirror_outage_and_escapes_names(browser, monkeypatch):
    client, who = browser
    path = BASE + "/callbacks"
    assert "hali yaratilmagan" in client.get(path).text
    assert not receipts._DB_PATH.exists()
    receipts.receive("<script>danger</script>", PHONE, {})
    reply = client.get(path)
    assert reply.status_code == 200 and reply.headers["cache-control"] == "no-store"
    assert "default-src 'none'" in reply.headers["content-security-policy"]
    assert PHONE in reply.text and "&lt;script&gt;" in reply.text and "<script>" not in reply.text
    assert path in client.get(BASE + "/console").text
    assert client.get(BASE + "/assets/parallel_callbacks.css").status_code == 200
    runtime.get_store.assert_not_awaited()
    for role, auth in [(Role.ADMIN, "session"), (Role.SELLER, "session"), (Role.OWNER, "token")]:
        who[0] = Principal("other", role, auth)
        resp = client.get(path)
        assert resp.status_code == 403 and PHONE not in resp.text
        assert path not in client.get(BASE + "/console").text
    who[0] = Principal("owner", Role.OWNER, "trusted_proxy")
    assert PHONE in client.get(path).text
    monkeypatch.setattr(receipts, "review", Mock(side_effect=sqlite3.OperationalError(PHONE)))
    error = client.get(path)
    assert error.status_code == 503 and PHONE not in error.text


def test_review_cursor_is_stable_despite_new_submissions(monkeypatch):
    monkeypatch.setattr(receipts, "PAGE", 2)
    for i in range(5):
        receipts.receive(f"Synthetic {i}", PHONE, {})
    first = receipts.review()
    receipts.receive("Another", PHONE, {})
    second = receipts.review(first["next"])
    last = receipts.review(second["next"])
    assert [x["name"] for page in [first, second, last] for x in page["items"]] == [
        f"Synthetic {i}" for i in range(4, -1, -1)]
    assert last["next"] is None


@pytest.mark.asyncio
async def test_ambiguity_is_held_even_when_notification_succeeds(monkeypatch):
    monkeypatch.setattr(cb, "is_quiet_hours", lambda now: False)
    monkeypatch.setattr(cb, "_send_alert", AsyncMock(return_value=True))
    amo = SimpleNamespace(ensure_lead=AsyncMock(side_effect=AmbiguousPhone), create_task=AsyncMock())
    outcome = await cb.handle_callback_request("Synthetic", PHONE, {}, amocrm=amo)
    assert outcome["hold"] == "ambiguous_phone" and outcome["alert"]
    assert outcome["lead_id"] is None and not outcome["task"]
    amo.create_task.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [{"entity_id": 6}, {"id": 1}, {"entity_type": "contacts"},
                                    {"text": "not the same"}, {"task_type_id": 9}, {"complete_till": 0}, {}])
async def test_task_readback_requires_exact_link_after_alert_failure(monkeypatch, change):
    from src.services.core.crm.parallel.remote import AmoRemote

    monkeypatch.setattr(cb, "is_quiet_hours", lambda now: False)
    monkeypatch.setattr(cb, "_send_alert", AsyncMock(side_effect=TimeoutError()))
    amo = SimpleNamespace(ensure_lead=AsyncMock(return_value=5), add_lead_tag=AsyncMock(),
                          create_task=AsyncMock(return_value={"_embedded": {"tasks": [{"id": 4}]}}))

    async def read(self, method, path):
        assert method == "get" and path == "/api/v4/tasks/4"
        sent = amo.create_task.await_args.kwargs
        return {"id": 4, "entity_id": 5, "entity_type": "leads", "task_type_id": 1,
                "text": sent["text"], "complete_till": sent["complete_till"], **change}

    monkeypatch.setattr(AmoRemote, "request", read)
    result = await cb.handle_callback_request("Synthetic", PHONE, {}, amocrm=amo)
    assert result["task"] is (not change)
    assert not result["alert"]
    amo.create_task.assert_awaited_once()


def test_local_widget_captures_without_outbound_or_mirror(browser, monkeypatch):
    client, _ = browser
    monkeypatch.setenv(cb.ENABLED_ENV, "0")
    monkeypatch.setenv("OISHA_CRM_PARALLEL_ENABLED", "1")
    monkeypatch.setenv("OISHA_CRM_CALLBACK_RECEIPTS", "1")
    monkeypatch.setattr(callback_widget, "_spawn", Mock())
    assert client.get("/api/callback-widget.js").headers["X-Oisha-Callback-Intake"] == "local"
    replies = [client.post(ENTRY, json={"phone": PHONE, "name": name})
               for name in ("Synthetic", " Synthetic ", "Another name")]
    assert all(r.status_code == 202 and r.json() == {"status": "accepted"} for r in replies)
    assert [i["state"] for i in receipts.review()["items"]] == ["overlap", "received"]
    page = client.get(BASE + "/callbacks")
    assert page.status_code == 200 and PHONE in page.text
    assert "Oisha CRM qabul qildi" in page.text and "Oisha CRMʼda saqlanadi" in page.text
    callback_widget._spawn.assert_not_called()
    cb._get_amocrm.assert_not_called()
    cb._send_alert.assert_not_awaited()
    runtime.get_store.assert_not_awaited()


@pytest.mark.parametrize("crm,receipt_flag", [("0", "1"), ("1", "0"), ("1", "true"), ("1", "1\n")])
def test_local_intake_requires_explicit_opt_in(browser, monkeypatch, crm, receipt_flag):
    client, _ = browser
    monkeypatch.setenv(cb.ENABLED_ENV, "0")
    monkeypatch.setenv("OISHA_CRM_PARALLEL_ENABLED", crm)
    monkeypatch.setenv("OISHA_CRM_CALLBACK_RECEIPTS", receipt_flag)
    assert client.get("/api/callback-widget.js").headers["X-Oisha-Callback-Intake"] == "disabled"
    assert client.post(ENTRY, json={"phone": PHONE}).status_code == 404
    assert not receipts._DB_PATH.exists()


def test_existing_forwarding_stays_enabled_when_receipts_configured(browser, monkeypatch):
    client, _ = browser
    monkeypatch.setenv("OISHA_CRM_PARALLEL_ENABLED", "1")
    monkeypatch.setenv("OISHA_CRM_CALLBACK_RECEIPTS", "1")
    assert client.get("/api/callback-widget.js").headers["X-Oisha-Callback-Intake"] == "forward"


def test_owner_can_compare_across_pages_and_cooldowns_without_exposing_number_in_url(browser, monkeypatch):
    client, who = browser
    path = BASE + "/callbacks"
    clock = [10_000]
    monkeypatch.setattr(receipts, "time", SimpleNamespace(time=lambda: clock[0]))
    monkeypatch.setattr(receipts, "PAGE", 1)
    receipts.receive("First", PHONE, {}, local_only=True)
    clock[0] += receipts.WINDOW + 1
    receipts.receive("Unrelated", "+998000000002", {}, local_only=True)
    receipts.receive("Second", PHONE, {}, local_only=True)
    original = receipts._DB_PATH.read_bytes()
    page = client.get(path)
    assert "Raqam boʻyicha solishtirish" in page.text
    assert "?related=3" in page.text and "?related=" + PHONE not in page.text
    assert "Raqam boʻyicha solishtirish" not in client.get(path + "?before=3").text
    group = client.get(path + "?related=3")
    assert "Second" in group.text and "Unrelated" not in group.text and "First" not in group.text
    assert "Barcha soʻrovlarga qaytish" in group.text and "before=3&amp;related=3" in group.text
    older = client.get(path + "?related=3&before=3")
    assert "First" in older.text and "Unrelated" not in older.text and "Second" not in older.text
    assert "Barcha soʻrovlarga qaytish" in older.text
    assert PHONE not in client.get(path + "?related=99999").text
    assert client.get(path + "?related=0").status_code == 422
    assert client.get(path + "?related=9223372036854775808").status_code == 422
    for role, auth in [(Role.SELLER, "session"), (Role.ADMIN, "session"), (Role.OWNER, "bearer")]:
        who[0] = Principal("synthetic", role, auth)
        denied = client.get(path + "?related=3")
        assert denied.status_code == 403 and PHONE not in denied.text
    assert receipts._DB_PATH.read_bytes() == original
    runtime.get_store.assert_not_awaited()
    cb._get_amocrm.assert_not_called()


def test_confirmed_receipt_cannot_alias_an_unresolved_phone_or_reveal_its_group(browser):
    client, _ = browser
    key = receipts.receive("Synthetic", PHONE, {})
    receipts.receive("Different", PHONE, {}, local_only=True)
    assert all(item["repeated"] for item in receipts.review()["items"])
    receipts.record_result(key, {"lead_id": 7, "task": True})
    outstanding = receipts.review()["items"]
    assert len(outstanding) == 1 and not outstanding[0]["repeated"]
    assert not receipts.review(related=key[0])["items"]
    assert PHONE not in client.get(BASE + "/callbacks?related=" + str(key[0])).text
