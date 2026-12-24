"""Synthetic, read-only Instagram history scenarios. No live accounts or personal data."""
import sqlite3
from collections import Counter
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src import local_storage
from src.services.core.instagram.history_archive import Inbox, collect

PHONE = "+998901234567"
OTHER = "+998931112233"


@pytest.fixture
def paths(tmp_path, monkeypatch):
    chat = tmp_path / "chat?#.db"
    primary = tmp_path / "main.sqlite"
    monkeypatch.setenv("OISHA_CHAT_DB_PATH", str(chat))
    monkeypatch.setenv("OISHA_SHARED_SQLITE_PATH", str(primary))
    monkeypatch.chdir(tmp_path)
    local_storage.configured_path.cache_clear()
    yield chat, primary
    local_storage.configured_path.cache_clear()


def graph(*pages):
    return SimpleNamespace(configured=True, instagram_account_id="100", page_id="222",
                           _get_json=Mock(side_effect=pages))


def message(mid="msg", sender="123", to="100", text=PHONE):
    return {"id": mid, "from": {"id": sender, "username": "Demo.Test"},
            "to": {"data": [{"id": to}]}, "message": text}


def page(*messages, cursor="", tid="thread"):
    result = {"ok": True, "data": [{"id": tid, "messages": {"data": list(messages)}}]}
    if cursor:
        result["paging"] = {"next": "https://invalid.example/private", "cursors": {"after": cursor}}
    return result


def make_chat(path):
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
            CREATE TABLE dialogs (id INTEGER, channel TEXT, external_id TEXT);
            CREATE TABLE dialog_messages (dialog_id INTEGER, direction TEXT, author TEXT, text TEXT);
            CREATE TABLE chat_requests (dialog_id INTEGER, category TEXT, amocrm_lead_id INTEGER);
            INSERT INTO dialogs VALUES (1,'instagram','123'),(2,'telegram','123'),(3,'instagram','bogus');
            INSERT INTO chat_requests VALUES (1,'lead',7),(1,'suggestion',8),(2,'lead',9),(1,'lead',-1);
        """)
        db.executemany("INSERT INTO dialog_messages VALUES (?,?,?,?)", [
            (1, "in", "client", PHONE), (1, "out", "ai", OTHER), (1, "in", "ai_draft", OTHER),
            (2, "in", "client", OTHER), (3, "in", "client", OTHER),
        ])
        db.commit()


def make_log(path):
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE message_logs (user_id INTEGER, message_text TEXT, is_ai_reply BOOLEAN)")
        db.executemany("INSERT INTO message_logs VALUES (?,?,?)", [
            ("ig_123", PHONE, 0), ("ig_123", OTHER, 1), ("ig_comment_123", OTHER, 0),
            ("ig_234", OTHER, 0), ("ig_234", "stop", 0), ("ig_432x", OTHER, 0),
            ("ig_100", OTHER, 0), ("ig_123", OTHER, None), (123, OTHER, 0),
        ])
        db.commit()


def test_merge_and_read_only(paths, monkeypatch):
    make_chat(paths[0])
    make_log(paths[1])
    original = sqlite3.connect

    def guarded(path, **kwargs):
        assert path.endswith("?mode=ro") and kwargs["uri"]
        connection = original(path, **kwargs)
        with pytest.raises(sqlite3.OperationalError):
            connection.execute("CREATE TABLE should_fail(id INTEGER)")
        return connection

    monkeypatch.setattr(sqlite3, "connect", guarded)
    counts = Counter()
    data = collect(graph(page(message())), counts)
    assert set(data) == {"123", "234"}
    assert data["123"] == Inbox(names={"demo.test"}, numbers={PHONE}, leads={7}, messages=3)
    assert data["234"].blocked
    assert counts["archive_incoming"] == counts["meta_incoming"] == 1
    assert counts["log_incoming"] == 3
    assert not any(counts[x] for x in ("archive_error", "log_error", "meta_error"))


def test_graph_filters_and_paging(paths):
    first = page(message(), message("out", "100", "123", OTHER),
                 message("spoof", "123", "999", OTHER), message("bad", "x", "100", OTHER),
                 message("group", text=OTHER), cursor="abc")
    first["data"][0]["messages"]["data"][-1]["to"]["data"].append({"id": "123"})
    second = page(message("later", "234"), tid="later")
    second["data"][0]["messages"]["paging"] = {"next": "private"}
    client = graph(first, second)
    counts = Counter()
    data = collect(client, counts)
    assert set(data) == {"123", "234"}
    assert data["123"].numbers == {PHONE}
    assert counts["meta_threads"] == counts["meta_incoming"] == 2
    assert counts["meta_limited"] == 1
    first_call, next_call = client._get_json.call_args_list
    assert first_call.args == next_call.args == ("222/conversations",)
    assert first_call.kwargs["params"]["platform"] == "instagram"
    assert "messages.limit(20)" in first_call.kwargs["params"]["fields"]
    assert next_call.kwargs["params"]["after"] == "abc"
    assert not any(path.exists() for path in paths)


def test_fallback_and_missing_archive(paths, monkeypatch):
    monkeypatch.delenv("OISHA_SHARED_SQLITE_PATH")
    monkeypatch.setattr(local_storage, "_SELECTOR", paths[1])
    (paths[1].parent / "data").mkdir()
    make_log(paths[1].parent / "data" / "bot.db")
    counts = Counter()
    data = collect(graph(TimeoutError()), counts)
    assert counts["archive_error"] == counts["meta_error"] == 1
    assert counts["log_error"] == 0
    assert data["123"].numbers == {PHONE}


@pytest.mark.parametrize("invalid", ["", "100?a", "0", None])
def test_refuse_unknown_recipient(paths, invalid):
    client = graph(page(message()))
    client.instagram_account_id = invalid
    counts = Counter()
    assert collect(client, counts) == {}
    client._get_json.assert_not_called()
    assert counts["meta_error"] == counts["archive_error"] == counts["log_error"] == 1


def test_loop_protection_and_id_dedup(paths):
    thread = page(*(message(str(i)) for i in range(20)), cursor="repeated")
    client = graph(verified(), thread, thread)
    client.page_id = ""
    counts = Counter()
    data = collect(client, counts)
    assert data["123"].messages == 20
    assert counts["meta_error"] == counts["meta_threads"] == counts["meta_limited"] == 1
    assert client._get_json.call_count == 3
    assert client._get_json.call_args.args == ("me/conversations",)


def test_failure_isolation(paths):
    make_chat(paths[0])
    paths[1].write_bytes(b"invalid" * 100)
    counts = Counter()
    data = collect(graph({"ok": False}), counts)
    assert data["123"].numbers == {PHONE}
    assert counts["log_error"] == counts["meta_error"] == 1
    assert counts["archive_error"] == counts["meta_incoming"] == 0


@pytest.mark.parametrize("text", ["stop", "Telefon qilmang", "Это номер моего брата", "Другой человек",
                                  "Бу акамнинг рақами", "Doʻstimning nomeri", "Sherzodning raqami",
                                  "Bu akamning raqami", "my friend’s number", "bu meniki emas"])
def test_block_other_people_and_refusals(text):
    item = Inbox()
    item.add(PHONE)
    item.add(text)
    item.add(OTHER)
    assert item.blocked
    assert item.messages == 3
    assert text not in repr(item)


def test_merge_only_valid_phone_evidence():
    item = Inbox()
    item.add("Mening raqamim 90 123 45 67")
    item.add("Telefon raqami +998 90 123 45 67")
    item.add("ID 931112233")
    item.add(None)
    item.add("")
    assert item == Inbox(numbers={PHONE}, messages=3)


def test_malformed_record_does_not_hide_other_messages(paths):
    client = graph(page({"id": "a", "to": ["100"], "from": 123}, message()))
    counts = Counter()
    data = collect(client, counts)
    assert data["123"].numbers == {PHONE}
    assert counts["meta_unverified"] == 1


def test_diagnostics_distinguish_access_and_direction(paths):
    bad = message("other", to="101")
    outbound = message("out", sender="100", to="123")
    client = graph(page(bad, outbound, cursor="second"), {"ok": False, "error_code": 200})
    counts = Counter()
    assert collect(client, counts) == {}
    assert counts["meta_configured"] == counts["meta_unverified"] == counts["meta_error"] == 1
    assert counts["meta_error_code"] == 200


@pytest.mark.asyncio
async def test_remote_logs_keyset_and_local_filter(paths, monkeypatch):
    from unittest.mock import AsyncMock

    from src.services.core.instagram.history_archive import gather_logs
    from src.settings import settings

    monkeypatch.delenv("OISHA_SHARED_SQLITE_PATH")
    monkeypatch.setattr(local_storage, "_SELECTOR", paths[1])
    monkeypatch.setattr(settings, "TURSO_DATABASE_URL", "libsql://sample.invalid")
    pool = SimpleNamespace(local_path=None, url="https://sample.invalid", execute=AsyncMock())
    pool.execute.side_effect = [[{"id": i + 1, "sender": "123", "message_text": PHONE}
                                 for i in range(250)], [
        {"id": 251, "sender": "123", "message_text": "stop"},
        {"id": 252, "sender": "100", "message_text": OTHER},
    ]]
    counts = Counter()
    data = collect(graph({"ok": True, "data": []}), counts)
    await gather_logs(data, counts, pool, "100")
    assert set(data) == {"123"} and data["123"].blocked
    assert counts["log_incoming"] == counts["turso_incoming"] == 251
    assert counts["log_error"] == counts["turso_error"] == 0
    first, second = pool.execute.call_args_list
    assert first.args[0].startswith("SELECT") and "is_ai_reply=0" in first.args[0]
    assert first.args[1][0] == 0 and second.args[1][0] == 250


@pytest.mark.asyncio
async def test_remote_failure_and_skip_local(paths, monkeypatch):
    from unittest.mock import AsyncMock

    from src.services.core.instagram.history_archive import gather_logs
    from src.settings import settings

    counts = Counter()
    monkeypatch.setattr(settings, "TURSO_DATABASE_URL", "libsql://sample.invalid")
    make_log(paths[1])
    pool = SimpleNamespace(local_path=None, url="https://sample.invalid", execute=AsyncMock(side_effect=TimeoutError))
    await gather_logs({}, counts, pool)
    pool.execute.assert_not_called()
    monkeypatch.delenv("OISHA_SHARED_SQLITE_PATH")
    monkeypatch.setattr(local_storage, "_SELECTOR", paths[1].parent / "absent")
    local_storage.configured_path.cache_clear()
    await gather_logs({}, counts, pool)
    assert counts["log_error"] == counts["turso_error"] == 1


def test_held_numbers_are_only_for_conflict_detection():
    item = Inbox()
    item.add("Bu akamning raqami " + PHONE)
    item.add(OTHER)
    assert item.blocked and not item.numbers and item.held_numbers == {PHONE, OTHER}
    after_stop = Inbox()
    after_stop.add("Stop")
    after_stop.add(PHONE)
    assert not after_stop.numbers and after_stop.held_numbers == {PHONE}


def test_missing_messages_does_not_hide_next_thread(paths):
    first = page(message())
    first["data"][:0] = [{"id": "absent"}, {"id": "missing", "messages": {}}]
    counts = Counter()
    assert collect(graph(first, {"ok": True, "id": "absent"}, {"ok": True, "id": "missing"}), counts)["123"].numbers == {PHONE}
    assert counts["meta_threads"] == 3 and counts["meta_missing"] == 2
    assert not counts["meta_error"]


@pytest.mark.parametrize("error", [{"error_code": 1}, {"error_code": 2}, {"status_code": 500}])
def test_retry_large_graph_page_once(paths, error):
    client = graph({"ok": False, **error}, page(message(), cursor="next"),
                   page(message("later", "234"), tid="later"))
    counts = Counter()
    assert set(collect(client, counts)) == {"123", "234"}
    assert not counts["meta_error"] and not counts["meta_error_code"]
    assert [c.kwargs["params"]["limit"] for c in client._get_json.call_args_list] == [5, 1, 1]
    client = graph({"ok": False, **error}, {"ok": False, **error})
    assert not collect(client, counts)
    assert counts["meta_error"] == 1 and client._get_json.call_count <= 4


def verified():
    return {"ok": True, "id": "222", "instagram_business_account": {"id": "100"}}


@pytest.mark.parametrize("transport", [TimeoutError(), {"ok": False, "error": "meta_graph_unreachable"}])
def test_transport_retry_without_new_credentials(paths, transport):
    counts = Counter()
    client = graph(transport, page(message()))
    assert collect(client, counts)["123"].numbers == {PHONE}
    assert counts["meta_fallback"] == counts["meta_timeout"] + counts["meta_unreachable"] == 1
    assert not counts["meta_error"]


def test_lookup_thread_when_expansion_rejected(paths):
    invalid = {"ok": False, "error_code": 100, "status_code": 400}
    client = graph(invalid, {"ok": True, "data": [{"id": "thread-A"}]},
                   {"ok": True, "id": "thread-A", "messages": {"data": [message()]}})
    counts = Counter()
    assert collect(client, counts)["123"].numbers == {PHONE}
    assert counts["meta_invalid"] == counts["meta_details"] == 1
    assert not counts["meta_error"]
    _, listed, detail = client._get_json.call_args_list
    assert listed.kwargs["params"]["fields"] == "id"
    assert detail.args == ("thread-A",)


@pytest.mark.parametrize("wrong", ["id", "instagram_business_account"])
def test_me_only_when_identity_matches(paths, wrong):
    proof = verified()
    proof[wrong] = "432" if wrong == "id" else {"id": "432"}
    fail = {"ok": False, "error_code": 100, "status_code": 400}
    client = graph(fail, fail, proof, page(message()))
    counts = Counter()
    assert not collect(client, counts)
    assert counts["meta_mismatch"] == 1 and counts["meta_error"] == 1
    assert not counts["meta_verified"] and client._get_json.call_count == 3


def test_me_verified_page_fallback(paths):
    fail = {"ok": False, "error_code": 100, "status_code": 400}
    client = graph(fail, fail, verified(), page(message()))
    counts = Counter()
    assert collect(client, counts)["123"].numbers == {PHONE}
    assert client._get_json.call_args.args == ("me/conversations",)
    assert counts["meta_verified"] == 1 and not counts["meta_error"]


def test_no_fallback_when_permission_denied(paths):
    failure = {"ok": False, "error_code": 200, "status_code": 403, "error": PHONE}
    client = graph(failure, page(message()))
    counts = Counter()
    assert not collect(client, counts)
    assert counts["meta_status"] == 403 and counts["meta_permission"] == 1
    assert client._get_json.call_count == 1 and PHONE not in repr(counts)


def test_malformed_thread_skipped_and_mismatched_detail_excluded(paths):
    first = page(message())
    first["data"][:0] = [{"id": "m"}, None, {"id": "../me?secret"}]
    wrong = {"ok": True, "id": "not-m", "messages": {"data": [message(text=OTHER)]}}
    client = graph(first, wrong)
    counts = Counter()
    assert collect(client, counts)["123"].numbers == {PHONE}
    assert counts["meta_invalid"] and counts["meta_missing"] and client._get_json.call_count == 2


def test_missing_to_recovered_by_thread_read(paths):
    partial = message()
    partial.pop("to")
    client = graph(page(partial), {"ok": True, "id": "thread", "messages": {"data": [message()]}})
    counts = Counter()
    assert collect(client, counts)["123"].numbers == {PHONE}
    assert counts["meta_details"] == 1 and not counts["meta_unverified"]


def test_wrong_actual_id_when_page_unset(paths):
    client = graph({"ok": True, "id": "222", "instagram_business_account": {"id": "101"}}, page(message()))
    client.page_id = ""
    counts = Counter()
    assert not collect(client, counts)
    assert counts["meta_mismatch"] == 1 and client._get_json.call_count == 1
