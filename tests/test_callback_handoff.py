"""Synthetic website receipts. No CRM connection, userbot, external writes or notifications."""
import json
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from scripts import callback_backup as backup
from src.api import security
from src.api.crm.navigation import BOARD, CALLBACKS, INBOX, otp_destination
from src.api.rbac import Principal, Role
from src.api.crm.routes import callback_inbox as ui
from src.api.crm.routes import parallel_crm
from src.services.core.leads import callback_assignments as handoff
from src.services.core.leads import callback_outcomes as outcomes
from src.services.core.leads import callback_receipts as receipts
from src.services.core.leads import callback_request, callback_roster

PHONE = "+998900000000"
OWNER = Principal("synthetic-owner", Role.OWNER, "session")
ALPHA = Principal("1111001", Role.SELLER, "session")
BETA = Principal("2222002", Role.SELLER, "session")
HEADERS = {"origin": "http://testserver", "X-Oisha-CRM": "1"}


@pytest.fixture
def web(monkeypatch, tmp_path):
    who = [OWNER]
    monkeypatch.setattr(security, "authorize_connection", lambda request: who[0])
    app = FastAPI()
    app.include_router(parallel_crm.router)
    monkeypatch.setattr(receipts, "_DB_PATH", tmp_path / "synthetic.db")
    now = int(time.time()) - 30
    monkeypatch.setattr(receipts, "time", SimpleNamespace(time=lambda: now))
    team = callback_roster.team_roster
    path = tmp_path / "synthetic-team.db"
    monkeypatch.setattr(team, "DEFAULT_DB_PATH", path)
    members = [SimpleNamespace(slug=slug, tg_user_id=int(person.subject), name=slug, role="seller")
               for slug, person in (("alpha", ALPHA), ("beta", BETA))]
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE crm_seller_accounts(slug,role)")
        db.executemany("INSERT INTO crm_seller_accounts VALUES(?,?)", [(s.slug, s.role) for s in members])
    monkeypatch.setattr(team, "get_active_staff", lambda **kw: members)
    former = {}
    monkeypatch.setattr(team, "former_staff_tg_ids", lambda **kw: former)
    monkeypatch.setenv("OISHA_CRM_SELLER_ENUM_MAP_JSON", json.dumps({ALPHA.subject: 10, BETA.subject: 20}))
    monkeypatch.setenv("OISHA_CRM_PARALLEL_ENABLED", "1")
    meta = {"sync": {"state": "ready"}, "cursor_contacts": now + 1, "cursor_leads": now + 1,
            "checked_leads": now + 2, "checked_contacts": now + 2}
    meta["phone_revision"] = 1

    async def query(*args):
        return [{"key": k, "value": json.dumps(v), "total": len(meta)} for k, v in meta.items()]

    store = SimpleNamespace(sql=query)
    monkeypatch.setattr(ui.runtime, "get_store", AsyncMock(return_value=store))
    monkeypatch.setattr(ui, "phone_index", AsyncMock(return_value=({}, {})))
    keys = {seller.name: seller.key for seller in callback_roster.directory().values()}
    return SimpleNamespace(client=TestClient(app), who=who, keys=keys, members=members,
                           former=former, path=path, meta=meta)


def _request(web, name="Synthetic <script>", phone=PHONE, *, local=True):
    receipts.receive(name, phone, {}, local_only=local)
    item = receipts.review()["items"][0]
    return CALLBACKS + "/" + str(item["id"]) + "/assignment", {
        "seller": web.keys["alpha"], "version": item["version"], "stamp": item["stamp"],
    }


def test_owner_can_assign_revoke_and_reassign_but_only_one_seller_sees_contact(web):
    client = web.client
    web.who[0] = ALPHA
    assert client.get(INBOX).status_code == 200 and not receipts._DB_PATH.exists()
    assert INBOX in client.get(BOARD).text
    assert otp_destination(INBOX, "seller") == INBOX
    assert otp_destination(INBOX, "owner") is None
    web.who[0] = OWNER
    path, body = _request(web)
    result = client.get(CALLBACKS)
    assert result.status_code == 200 and "data-assign" in result.text and "data-revoke" not in result.text
    assert ALPHA.subject not in result.text and body["stamp"] in result.text and web.keys["alpha"] in result.text
    assert "&lt;script&gt;" in result.text and "script-src 'self'" in result.headers["content-security-policy"]
    assert client.get("/api/crm/parallel/assets/parallel_callbacks.js").status_code == 200
    assert client.post(path, json=body, headers=HEADERS).json() == {"assigned": True, "version": 1}
    assert client.post(path, json=body, headers=HEADERS).status_code == 409
    revoke = {**body, "version": 1, "seller": None}
    assert "data-revoke" in client.get(CALLBACKS).text
    assert client.post(path, json={**revoke, "seller": web.keys["beta"]}, headers=HEADERS).status_code == 409
    web.who[0] = ALPHA
    response = client.get(INBOX)
    assert PHONE in response.text and "&lt;script&gt;" in response.text and "data-id" not in response.text
    assert response.headers["cache-control"] == "no-store" and "script-src 'self'" in response.headers["content-security-policy"]
    assert "unsafe-inline" not in response.headers["content-security-policy"]
    assert web.keys["alpha"] not in response.text and "beta" not in response.text
    assert client.get(CALLBACKS).status_code == 403
    web.who[0] = BETA
    assert PHONE not in client.get(INBOX, params={"subject": ALPHA.subject}).text
    web.who[0] = OWNER
    web.meta["sync"]["state"] = "offline"
    web.former[int(ALPHA.subject)] = "left"
    assert client.post(path, json=revoke, headers=HEADERS).json() == {"assigned": False, "version": 2}
    web.former.clear()
    web.meta["sync"]["state"] = "ready"
    assert client.post(path, json={**body, "version": 2, "seller": web.keys["beta"]}, headers=HEADERS).status_code == 200
    web.who[0] = ALPHA
    assert PHONE not in client.get(INBOX).text
    web.who[0] = BETA
    assert PHONE in client.get(INBOX).text
    assert receipts.review()["items"][0]["state"] == "received"


def test_reject_bad_origin_body_roles_and_unverified_selection(web):
    path, body = _request(web)
    for headers in ({"origin": "http://testserver"}, {"X-Oisha-CRM": "1"}, {**HEADERS, "origin": "https://other"}):
        assert web.client.post(path, json=body, headers=headers).status_code == 403
    for invalid in ({"stamp": body["stamp"], "version": 0}, {**body, "version": False},
                    {**body, "actor": "owner"}, {**body, "seller": "alpha"}):
        assert web.client.post(path, json=invalid, headers=HEADERS).status_code == 422
    for wrong in ({"stamp": "0" * 64}, {"seller": "0" * 64}, {"seller": None}):
        assert web.client.post(path, json={**body, **wrong}, headers=HEADERS).status_code == 409
    for principal in (ALPHA, Principal("owner", Role.OWNER, "token"), Principal("a", Role.ADMIN, "session"),
                      Principal("o", Role.OWNER, "session", path_prefix=CALLBACKS)):
        web.who[0] = principal
        assert web.client.post(path, json=body, headers=HEADERS).status_code == 403
    for principal in (OWNER, Principal(ALPHA.subject, Role.SELLER, "trusted_proxy")):
        web.who[0] = principal
        assert web.client.get(INBOX).status_code == 403
    assert receipts.review()["items"][0]["version"] == 0


@pytest.mark.parametrize("issue", ["former", "ambiguous", "lost", "role", "remapped", "shared"])
def test_lost_identity_cannot_read_inbox_or_expose_old_callback(web, issue, monkeypatch):
    path, body = _request(web)
    assert web.client.post(path, json=body, headers=HEADERS).status_code == 200
    if issue == "former":
        web.former[int(ALPHA.subject)] = "left"
    if issue == "ambiguous":
        web.members.append(web.members[0])
    if issue == "lost":
        web.path.unlink()
    if issue == "role":
        web.members[0].role = "viewer"
    if issue in ("remapped", "shared"):
        mapping = {ALPHA.subject: 20 if issue == "shared" else 30, BETA.subject: 20}
        monkeypatch.setenv("OISHA_CRM_SELLER_ENUM_MAP_JSON", json.dumps(mapping))
    web.who[0] = ALPHA
    response = web.client.get(INBOX)
    assert response.status_code == (200 if issue == "remapped" else 403)
    assert PHONE not in response.text
    web.who[0] = OWNER
    assert "data-revoke" in web.client.get(CALLBACKS).text
    assert web.client.post(path, json={**body, "seller": None, "version": 1}, headers=HEADERS).status_code == 200
    assert web.client.post(path, json={**body, "version": 2}, headers=HEADERS).status_code == 409


@pytest.mark.parametrize("hold", ["overlap", "prefix", "pending", "contact", "deal", "lag", "sync", "missing", "race", "mirror_change"])
def test_duplicate_or_stale_input_never_auto_links(web, hold):
    path, body = _request(web, local=hold != "pending")
    if hold in ("overlap", "prefix"):
        receipts.receive("Synthetic other", PHONE if hold == "overlap" else "+00" + PHONE[1:], {}, local_only=True)
    if hold == "contact":
        ui.phone_index.return_value = ({PHONE[1:]: {8}}, {})
    if hold == "deal":
        ui.phone_index.return_value = ({}, {PHONE[1:]: {10}})
    if hold == "lag":
        web.meta["cursor_contacts"] -= 2
    if hold == "sync":
        web.meta["progress_leads"] = {"page": 1}
    if hold == "missing":
        ui.runtime.get_store.side_effect = RuntimeError("offline")
    if hold == "mirror_change":
        def moved(*args):
            web.meta["phone_revision"] += 1
            return {}, {}
        ui.phone_index.side_effect = moved
    if hold == "race":
        def another_arrives(*args):
            receipts.receive("Synthetic other", PHONE, {}, local_only=True)
            return {}, {}
        ui.phone_index.side_effect = another_arrives
    result = web.client.post(path, json=body, headers=HEADERS)
    assert result.status_code == (503 if hold == "missing" else 409)
    assert PHONE not in result.text
    assert all(i["version"] == 0 for i in receipts.review()["items"])


@pytest.mark.parametrize("alias", ["0998900000000", "8998900000000", "00998900000000", "900000000.0"])
def test_canonical_number_before_storage(alias):
    assert callback_request.normalize_phone(alias) == PHONE


def test_one_winner_across_workers(web):
    _, body = _request(web)
    def assign(key):
        try:
            handoff.change(1, 0, body["stamp"], key, OWNER.subject)
            return 1
        except handoff.Conflict:
            return 0
    with ThreadPoolExecutor(max_workers=2) as executor:
        assert sum(executor.map(assign, web.keys.values())) == 1
    assert receipts.review()["items"][0]["version"] == 1


@pytest.mark.parametrize("damage", ["missing", "rewind", "orphan", "altered", "gap", "bad_revoke"])
def test_backup_carries_forward_revocations_and_refuses_damaged_history(web, tmp_path, damage):
    _, body = _request(web)
    folder = tmp_path / "backups"
    now = datetime.now(UTC)
    path = receipts._DB_PATH
    assert backup.snapshot(path, folder, now) == "verified"
    handoff.change(1, 0, body["stamp"], body["seller"], OWNER.subject)
    assert backup.snapshot(path, folder, now) == "verified"
    handoff.change(1, 1, body["stamp"], None, OWNER.subject)
    assert backup.snapshot(path, folder, now) == "verified"
    saved = next(folder.glob("*.sqlite"))
    with closing(backup._reader(saved)) as db:
        history = backup._assignment_history(db)
        assert len(history) == 2 and history[1, 2][0] is None
    with closing(sqlite3.connect(path)) as db, db:
        db.execute({
            "missing": "DROP TABLE callback_assignments",
            "rewind": "DELETE FROM callback_assignments WHERE version=2",
            "orphan": "UPDATE callback_assignments SET receipt_id=4",
            "altered": "UPDATE callback_assignments SET changed_at=1",
            "gap": "DELETE FROM callback_assignments WHERE version=1",
            "bad_revoke": "UPDATE callback_assignments SET seller_key=actor WHERE version=2",
        }[damage])
    with pytest.raises(ValueError):
        backup.snapshot(path, folder, now)
    with closing(backup._reader(saved)) as db:
        assert backup._assignment_history(db) == history


OUTCOME = INBOX + "/outcome"


def _assigned(web):
    path, body = _request(web)
    assert web.client.post(path, json=body, headers=HEADERS).status_code == 200
    web.who[0] = Principal(ALPHA.subject, Role.SELLER, "session", path_prefix="/api/crm/parallel")
    item = handoff.inbox(ALPHA.subject, 1)["items"][0]
    assert item["reference"] in web.client.get(INBOX).text and item["revision"] == 0
    return path, body, {"reference": item["reference"], "outcome": "no_answer", "revision": 0}


def test_seller_report_is_distinct_from_actual_call_replay_and_receipt_state(web):
    _, _, body = _assigned(web)
    ui.runtime.get_store.reset_mock()
    ui.runtime.get_store.side_effect = AssertionError("outcomes must not use the mirror")
    assert web.client.post(OUTCOME, json=body, headers=HEADERS).json() == {"saved": True, "revision": 1}
    assert web.client.post(OUTCOME, json=body, headers=HEADERS).status_code == 409
    assert web.client.post(OUTCOME, json={**body, "revision": 1}, headers=HEADERS).json()["revision"] == 1
    assert "<strong>Javob bermadi</strong>" in web.client.get(INBOX).text
    update = {**body, "revision": 1, "outcome": "reached"}
    assert web.client.post(OUTCOME, json=update, headers=HEADERS).json()["revision"] == 2
    assert "<strong>Bogʻlandim</strong>" in web.client.get(INBOX).text
    web.who[0] = OWNER
    owner_page = web.client.get(CALLBACKS).text
    assert "alpha qaydi" in owner_page and "<strong>Bogʻlandim</strong>" in owner_page
    assert body["reference"] not in owner_page
    item = receipts.review()["items"][0]
    assert (item["state"], item["lead_id"], item["version"], item["assigned"]) == ("received", None, 1, web.keys["alpha"])
    ui.runtime.get_store.assert_not_awaited()


@pytest.mark.parametrize("new", ["alpha", "beta"])
def test_old_edits_and_results_cannot_cross_assignment_boundaries(web, new):
    path, assignment, body = _assigned(web)
    assert web.client.post(OUTCOME, json=body, headers=HEADERS).status_code == 200
    stale = {**body, "revision": 1, "outcome": "reached"}
    web.who[0] = OWNER
    revoke = {**assignment, "seller": None, "version": 1}
    assert web.client.post(path, json=revoke, headers=HEADERS).status_code == 200
    assert "Oldingi biriktirish" in web.client.get(CALLBACKS).text
    web.who[0] = ALPHA
    assert web.client.post(OUTCOME, json=stale, headers=HEADERS).status_code == 409
    web.who[0] = OWNER
    again = {**assignment, "seller": web.keys[new], "version": 2}
    assert web.client.post(path, json=again, headers=HEADERS).status_code == 200
    web.who[0] = BETA if new == "beta" else ALPHA
    page = web.client.get(INBOX).text
    assert 'data-revision="0"' in page and body["reference"] not in page
    assert "<strong>Javob bermadi</strong>" not in page and "alpha" not in page
    assert web.client.post(OUTCOME, json=body, headers=HEADERS).status_code == 409
    latest = handoff.inbox(web.who[0].subject, 1)["items"][0]
    assert latest["result"] is None
    replaced = {**body, "outcome": "retry", "reference": latest["reference"]}
    assert web.client.post(OUTCOME, json=replaced, headers=HEADERS).status_code == 200
    web.who[0] = OWNER
    assert "Oldingi biriktirish" not in web.client.get(CALLBACKS).text


def test_manual_status_needs_same_origin_active_seller_and_current_private_reference(web):
    _, _, body = _assigned(web)
    for headers in ({}, {"origin": "http://testserver"}, {"X-Oisha-CRM": "1"}, {**HEADERS, "origin": "https://other"}):
        assert web.client.post(OUTCOME, json=body, headers=headers).status_code == 403
    for fields in ({"outcome": "won"}, {"revision": False}, {"actor": ALPHA.subject}, {"reference": "1"}):
        assert web.client.post(OUTCOME, json={**body, **fields}, headers=HEADERS).status_code == 422
    for who in (OWNER, Principal("admin", Role.ADMIN, "session"), Principal(ALPHA.subject, Role.SELLER, "token")):
        web.who[0] = who
        assert web.client.post(OUTCOME, json=body, headers=HEADERS).status_code == 403
    web.who[0] = BETA
    other = web.client.post(OUTCOME, json=body, headers=HEADERS)
    missing = web.client.post(OUTCOME, json={**body, "reference": "0" * 64}, headers=HEADERS)
    assert other.status_code == missing.status_code == 409 and other.text == missing.text
    assert PHONE not in other.text and other.headers["cache-control"] == "no-store"
    web.who[0] = ALPHA
    web.former[int(ALPHA.subject)] = "left"
    assert web.client.post(OUTCOME, json=body, headers=HEADERS).status_code == 403
    assert receipts.review()["items"][0]["result"] is None


def test_concurrent_manual_results_do_not_overwrite(web):
    _, _, body = _assigned(web)

    def record(code):
        try:
            return outcomes.record(ALPHA.subject, body["reference"], 0, code)
        except outcomes.Stale:
            return 0

    with ThreadPoolExecutor(max_workers=2) as executor:
        assert sum(executor.map(record, ["retry", "reached"])) == 1


@pytest.mark.parametrize("damage", ["drop", "rewind", "changed", "invalid", "seller", "orphan", "revoked", "clock", "late", "gap", "author", "blank"])
def test_backup_preserves_private_outcomes_after_reassignment(web, tmp_path, damage):
    _, assignment, body = _assigned(web)
    folder = tmp_path / "backups"
    now = datetime.now(UTC)
    path = receipts._DB_PATH
    assert backup.snapshot(path, folder, now) == "verified"
    outcomes.record(ALPHA.subject, body["reference"], 0, "retry")
    outcomes.record(ALPHA.subject, body["reference"], 1, "reached")
    handoff.change(1, 1, assignment["stamp"], None, OWNER.subject)
    handoff.change(1, 2, assignment["stamp"], web.keys["beta"], OWNER.subject)
    ref = handoff.inbox(BETA.subject, 1)["items"][0]["reference"]
    outcomes.record(BETA.subject, ref, 0, "wrong_number")
    assert backup.snapshot(path, folder, now) == "verified"
    saved = next(folder.glob("*.sqlite"))
    with closing(backup._reader(saved)) as db:
        history = backup._history(db)[1]
        assert len(history) == 3 and history[1, 3, 1][1] == "wrong_number"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute({
            "drop": "DROP TABLE callback_outcomes",
            "rewind": "DELETE FROM callback_outcomes WHERE revision=2",
            "changed": "UPDATE callback_outcomes SET outcome='no_answer' WHERE revision=2",
            "invalid": "UPDATE callback_outcomes SET outcome='paid'",
            "seller": "UPDATE callback_outcomes SET seller_key='foreign'",
            "orphan": "UPDATE callback_outcomes SET receipt_id=99",
            "revoked": "UPDATE callback_outcomes SET assignment_version=2 WHERE assignment_version=3",
            "clock": "UPDATE callback_outcomes SET recorded_at=1",
            "late": """INSERT INTO callback_outcomes
                       SELECT receipt_id,assignment_version,3,seller_key,'no_answer',recorded_at,seller_name
                       FROM callback_outcomes WHERE revision=2""",
            "gap": "DELETE FROM callback_outcomes WHERE revision=1",
            "author": "UPDATE callback_outcomes SET seller_name='Synthetic replacement'",
            "blank": "UPDATE callback_outcomes SET seller_name=' '",
        }[damage])
    with pytest.raises(ValueError):
        backup.snapshot(path, folder, now)
    with closing(backup._reader(saved)) as db:
        assert backup._history(db)[1] == history


def test_clock_rollback_cannot_block_withdrawal_or_break_next_backup(web, tmp_path, monkeypatch):
    _, assignment, body = _assigned(web)
    folder = tmp_path / "backups"
    now = datetime.now(UTC)
    outcomes.record(ALPHA.subject, body["reference"], 0, "reached")
    assert backup.snapshot(receipts._DB_PATH, folder, now) == "verified"
    before = int(time.time()) - 60
    monkeypatch.setattr(handoff, "time", SimpleNamespace(time=lambda: before))
    handoff.change(1, 1, assignment["stamp"], None, OWNER.subject)
    assert not handoff.inbox(ALPHA.subject, 1)["items"]
    assert backup.snapshot(receipts._DB_PATH, folder, now) == "verified"
    with closing(backup._reader(next(folder.glob("*.sqlite")))) as db:
        assignments, results = backup._history(db)
        assert assignments[1, 2][2] == before < results[1, 1, 1][2]


def test_owner_keeps_author_after_rename_and_departure_without_granting_access(web):
    web.members[0].name = "Synthetic <alpha>"
    _, _, body = _assigned(web)
    assert web.client.post(OUTCOME, json=body, headers=HEADERS).status_code == 200
    web.who[0] = OWNER
    web.members[0].name = "Synthetic replacement"
    assert "Synthetic &lt;alpha&gt; qaydi" in web.client.get(CALLBACKS).text
    web.former[int(ALPHA.subject)] = "left"
    page = web.client.get(CALLBACKS).text
    assert "Synthetic &lt;alpha&gt; qaydi" in page and "Synthetic <alpha>" not in page
    web.who[0] = ALPHA
    assert web.client.get(INBOX).status_code == 403
    web.who[0] = BETA
    assert "Synthetic &lt;alpha&gt;" not in web.client.get(INBOX).text
