"""Synthetic reverse-sync evidence with an isolated database and stubbed amoCRM transport."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.api.rbac import Principal, Role
from src.services.core.crm.parallel.remote import AmoRemote, RemoteUnavailable
from tests.test_parallel_crm import lead, store as store
from tests.test_parallel_crm_journal import add, snapshot
from tests.test_parallel_crm_write_scope import NOTE, PATCH, TASK, case as case, dispatch, submit


def audit(case, key):
    return case.store.pool.conn.execute(
        "SELECT state,reason FROM parallel_crm_audit WHERE operation_id=? ORDER BY seq DESC LIMIT 1",
        (key,),
    ).fetchone()


@pytest.mark.parametrize("patch,kind", [(PATCH, "lead"), (NOTE, "note"), (TASK, "task")])
def test_only_confirmed_sends_count_with_their_kind(case, patch, kind):
    key = submit(case, patch)
    row = dispatch(case, key)
    expected = ("applied", kind + "_verified_after_send")
    assert (row["state"], row["reason"]) == tuple(audit(case, key)) == expected
    assert dispatch(case, key)["reason"] == expected[1]
    assert len(case.posts) + len(case.remote.patches) == 1
    data = snapshot(case, focus_id=101, tracked=key)
    assert data["tracked_operation"]["reason"] == expected[1]
    page = data["operation_page"]
    assert page["verified"] == 1
    assert page["delivery"] == {
        "sent": 1, "last_sent": row["changed_at"], "leads": int(kind == "lead"),
        "notes": int(kind == "note"), "tasks": int(kind == "task"),
        "already_matched": 0, "recovered": 0, "legacy": 0,
    }


@pytest.mark.parametrize("mode", ["preexisting", "restart", "timeout"])
def test_matching_without_receipt_never_counts_as_sent_or_replays(case, mode):
    key = submit(case, PATCH)
    if mode == "timeout":
        case.remote.fail_after_patch = True
        assert dispatch(case, key)["state"] == "uncertain"
    else:
        if mode == "restart":
            asyncio.run(case.store.transition(key, "queued", "sending"))
            asyncio.run(case.store.recover())
        case.remote.item.update(PATCH)
    reason = "matched_before_send" if mode == "preexisting" else "matched_after_uncertain"
    assert dispatch(case, key)["reason"] == reason
    assert tuple(audit(case, key)) == ("applied", reason)
    assert dispatch(case, key)["reason"] == reason
    assert len(case.remote.patches) == int(mode == "timeout")
    page = snapshot(case)["operation_page"]
    assert page["verified"] == 1
    evidence = page["delivery"]
    assert evidence["sent"] == 0 and evidence["last_sent"] is None
    assert evidence["already_matched"] == int(mode == "preexisting")
    assert evidence["recovered"] == int(mode != "preexisting")


def test_summary_is_scoped_before_paging_and_does_not_promote_legacy_or_conflicts(case):
    add(case, 1, "applied", reason="note_verified_after_send", timestamp=1)
    add(case, 2, "applied", reason="task_verified_after_send", timestamp=2, actor="72")
    add(case, 3, "applied", reason="lead_verified_after_send", timestamp=3, current=6)
    add(case, 4, "conflict", reason="task_verified_after_send", timestamp=4)
    add(case, 5, "applied", reason="unknown", timestamp=500)
    for number in range(10, 115):
        add(case, number, "applied", reason="verified_by_readback", timestamp=number)
    first = snapshot(case)["operation_page"]
    assert first["delivery"] == snapshot(case, journal_offset=100)["operation_page"]["delivery"]
    assert (first["verified"], first["last_verified"]) == (106, 114)
    assert first["delivery"] == {
        "sent": 1, "last_sent": 1, "leads": 0, "notes": 1, "tasks": 0,
        "already_matched": 0, "recovered": 0, "legacy": 105,
    }
    case.who[0] = Principal("manager", Role.OWNER, "session")
    all_ops = snapshot(case)["operation_page"]["delivery"]
    assert all_ops["sent"] == 3 and all_ops["last_sent"] == 3
    assert all_ops["leads"] == all_ops["notes"] == all_ops["tasks"] == 1


@pytest.mark.parametrize("wrapped", [False, True])
def test_patch_acknowledges_one_exact_lead_and_equal_second_is_valid(case, wrapped):
    key = submit(case, PATCH)
    receipt = {"id": 101, "updated_at": 100}
    ack = {"_embedded": {"leads": [receipt]}} if wrapped else receipt
    remote = AmoRemote(None)
    remote.request = AsyncMock(side_effect=[case.remote.item, ack, {**case.remote.item, **PATCH}])
    case.sync.remote = remote
    assert dispatch(case, key)["reason"] == "lead_verified_after_send"
    assert [call.args[0] for call in remote.request.await_args_list] == ["get", "patch", "get"]


@pytest.mark.parametrize("ack", [
    {}, {"error": "synthetic"}, {"id": 102, "updated_at": 100}, {"id": "101", "updated_at": 100},
    {"id": 101}, {"id": 101, "updated_at": True}, {"id": 101, "updated_at": 99},
    {"id": 101, "updated_at": 102}, {"_embedded": {"leads": []}},
    {"_embedded": {"leads": [{"id": 101, "updated_at": 100}] * 2}},
    {"id": 101, "updated_at": 100, "_embedded": {"leads": [{"id": 102, "updated_at": 100}]}},
])
def test_invalid_receipt_or_stale_readback_never_certifies_even_if_another_actor_matches(case, ack):
    key = submit(case, PATCH)
    original = case.remote.item
    remote = AmoRemote(None)
    remote.request = AsyncMock(side_effect=[original, ack, {**original, **PATCH}, {**original, **PATCH}])
    case.sync.remote = remote
    assert dispatch(case, key)["state"] in ("uncertain", "conflict")
    dispatch(case, key)
    assert snapshot(case)["operation_page"]["delivery"]["sent"] == 0
    assert [call.args[0] for call in remote.request.await_args_list].count("patch") == 1


@pytest.mark.parametrize("field", ["status_id", "responsible_user_id", "pipeline_id", "updated_at"])
def test_direct_read_does_not_coerce_boolean_into_remote_identity(field):
    remote = AmoRemote(None)
    remote.request = AsyncMock(return_value=lead() | {field: True})
    with pytest.raises((ValueError, RemoteUnavailable)):
        asyncio.run(remote.lead(101))


@pytest.mark.parametrize("patch,kind", [(PATCH, "leads"), (NOTE, "notes"), (TASK, "tasks")])
@pytest.mark.parametrize("level", ["response", "embedded", "item"])
def test_explicit_errors_in_success_response_block_evidence(case, patch, kind, level):
    key = submit(case, patch)
    if kind == "leads":
        remote = AmoRemote(None)
        item = {"id": 101, "updated_at": 100}
        case.sync.remote = remote
    else:
        remote = case.remote
        item = {"id": 89}
    response = {"_embedded": {kind: [item]}}
    target = {"response": response, "embedded": response["_embedded"], "item": item}[level]
    target["errors"] = [{"code": "synthetic"}]
    if kind == "leads":
        remote.request = AsyncMock(side_effect=[case.remote.item, response, {**case.remote.item, **PATCH}])
    else:
        original = remote.request

        async def reply(method, path, **kwargs):
            actual = await original(method, path, **kwargs)
            return response if method == "post" else actual

        remote.request = reply
    assert dispatch(case, key)["state"] == "uncertain"
    assert snapshot(case)["operation_page"]["delivery"]["sent"] == 0


@pytest.mark.parametrize("method", ["patch", "post"])
def test_write_transport_cannot_follow_a_redirect(method):
    send = AsyncMock(return_value=SimpleNamespace(status_code=307))
    remote = AmoRemote(SimpleNamespace(base_url="https://synthetic.invalid", _request_with_auth=send))
    with pytest.raises(RemoteUnavailable):
        asyncio.run(remote.request(method, "/api/v4/leads/101", json={}))
    assert send.await_count == 1 and send.await_args.kwargs["allow_redirects"] is False
