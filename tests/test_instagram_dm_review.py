"""Meta App Review: sinov soʻzi va qaytarib olingan (unsend) xabarlar. Maʼlumotlar sintetik."""
from unittest.mock import AsyncMock, patch

import pytest

from src.database_pool import db_pool
from src.services.core.chat_manager import store
from src.services.core.instagram import direct_events, dm_unsend
from src.services.core.instagram import dm_manager as dm
from src.services.core.instagram import webhook_events as we
from src.services.core.instagram import webhook_processor as wp

ACCOUNT, SENDER = "42", "777001"
REPLY = 'Qaysi soha uchun? [LEAD_DATA: {"service_request": true}]'


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("OISHA_CHAT_DB_PATH", str(tmp_path / "chat.db"))
    monkeypatch.setenv("INSTAGRAM_DM_AUTOREPLY", "1")
    monkeypatch.delenv("INSTAGRAM_REVIEW_CODE", raising=False)
    monkeypatch.setattr(db_pool, "execute", AsyncMock(return_value=[]))
    monkeypatch.setattr(db_pool, "commit", AsyncMock())
    monkeypatch.setattr(wp, "_get_meta_credentials", lambda: ("tok", ACCOUNT))
    for state in (we._ad_senders, we._seen_dm_ids, we._dm_reply_log, dm_unsend._unsent, dm._state, wp._sender_locks):
        state.clear()
    yield
    we._ad_senders.clear()
    dm._state.clear()


class FakeDb:
    """message_logs oʻrnida: haqiqiy repozitoriy alohida testda."""

    def __init__(self):
        self.rows = []

    async def log_message(self, user_id, text, is_ai=False):
        self.rows.append((user_id, text, is_ai))

    async def get_recent_messages(self, user_id, limit=12):
        return []

    async def delete_client_message(self, user_id, matches):
        for row in reversed(self.rows):
            if row[0] == user_id and not row[2] and matches(row[1]):
                self.rows.remove(row)
                return 1
        return 0


def _payload(**message):
    return {"entry": [{"id": ACCOUNT, "messaging": [{"sender": {"id": SENDER}, "message": message}]}]}


async def _run(db, *payloads, replies=None):
    queued = list(replies or [REPLY])

    def next_reply(*_args, **_kwargs):
        text = queued[0] if len(queued) == 1 else queued.pop(0)
        return text, dm.DMLead(), None

    with patch.object(dm, "handle_dm", AsyncMock(side_effect=next_reply)) as handle, \
         patch("src.services.core.instagram.follow_gate.handle_message", AsyncMock(return_value=False)), \
         patch("src.services.core.instagram_agent.send_ig_reply", return_value=True) as send, \
         patch("src.services.core.instagram_agent.notify_crm"):
        for payload in payloads:
            await wp.process_instagram_webhook(payload, db)
    return handle, send


def _chat_texts():
    dialogs = store.list_dialogs()
    return [m["text"] for m in store.get_messages(dialogs[0]["id"])] if dialogs else []


@pytest.mark.parametrize("text,expected", [
    ("META TEST Logo narxi qancha?", (True, "Logo narxi qancha?")),
    ("meta  test: salom", (True, "salom")),
    ("META TEST", (True, "META TEST")),
    ("Bu meta test emas", (False, "Bu meta test emas")),
    ("META TESTER kerak", (False, "META TESTER kerak")),
])
def test_split_review_code(text, expected):
    assert we.split_review_code(text) == expected


def test_review_code_can_be_disabled(monkeypatch):
    monkeypatch.setenv("INSTAGRAM_REVIEW_CODE", "")
    assert we.split_review_code("META TEST salom") == (False, "META TEST salom")


@pytest.mark.asyncio
async def test_review_code_opens_conversation_without_ad():
    handle, send = await _run(
        FakeDb(), _payload(mid="a", text="META TEST Logo narxi qancha?"), _payload(mid="b", text="Kafe ochyapman"),
        replies=[REPLY, 'Kafe uchun qanday xizmat? [LEAD_DATA: {"service_request": true}]'])
    assert handle.await_args_list[0].args[1] == "Logo narxi qancha?"
    assert send.call_count == 2


@pytest.mark.asyncio
async def test_ordinary_dm_still_gets_no_auto_reply():
    _, send = await _run(FakeDb(), _payload(mid="a", text="Logo narxi qancha?"))
    send.assert_not_called()


@pytest.mark.asyncio
async def test_unsend_erases_one_copy_everywhere():
    db = FakeDb()
    await _run(db, _payload(mid="a", text="Salom"), _payload(mid="b", text="Raqamim 90 123 45 67"))
    assert [e.number for e in direct_events.pending()]
    dm._state[SENDER] = dm.DMLead(data={"phone": "+998901234567"})
    handle, send = await _run(db, _payload(mid="b", is_deleted=True))
    handle.assert_not_awaited()
    send.assert_not_called()
    assert [t for _, t, ai in db.rows if not ai] == ["Salom"]
    assert "Salom" in _chat_texts() and not any("123" in t for t in _chat_texts())
    assert direct_events.pending() == []
    assert SENDER not in dm._state


@pytest.mark.asyncio
async def test_unsend_updates_dialog_preview():
    store.record_message("instagram", SENDER, "birinchi")
    store.record_message("instagram", SENDER, "ikkinchi")
    await dm_unsend.remember("m2", SENDER, "ikkinchi")
    assert await dm_unsend.erase(SENDER, "m2", None)
    assert store.list_dialogs()[0]["last_text"] == "birinchi"


@pytest.mark.asyncio
async def test_unsend_before_message_prevents_storage():
    db = FakeDb()
    handle, _ = await _run(db, _payload(mid="a", is_deleted=True), _payload(mid="a", text="Salom"))
    handle.assert_not_awaited()
    assert db.rows == [] and _chat_texts() == []


@pytest.mark.asyncio
async def test_deleted_event_with_text_is_not_a_new_message():
    handle, _ = await _run(FakeDb(), _payload(mid="a", text="Salom", is_deleted=True))
    handle.assert_not_awaited()


@pytest.mark.asyncio
async def test_other_sender_cannot_erase():
    store.record_message("instagram", SENDER, "Salom")
    await dm_unsend.remember("a", SENDER, "Salom")
    assert not await dm_unsend.erase("999", "a", FakeDb())
    assert _chat_texts() == ["Salom"]


@pytest.mark.asyncio
async def test_failed_erase_keeps_id_for_retry():
    store.record_message("instagram", SENDER, "Salom")
    await dm_unsend.remember("a", SENDER, "Salom")
    db = FakeDb()
    db.delete_client_message = AsyncMock(side_effect=RuntimeError("down"))
    assert not await dm_unsend.erase(SENDER, "a", db)
    assert dm_unsend._lookup("a", SENDER)


@pytest.mark.asyncio
async def test_repository_deletes_only_newest_client_copy(tmp_path):
    aiosqlite = pytest.importorskip("aiosqlite")
    from src.db.repositories.messages import MessageRepository

    async with aiosqlite.connect(tmp_path / "bot.db") as conn:
        repo = MessageRepository.__new__(MessageRepository)
        repo._get_conn = AsyncMock(return_value=conn)
        await conn.execute("CREATE TABLE users (user_id, last_ai_message_at, last_client_message_at, last_seen)")
        await conn.execute("CREATE TABLE message_logs (id INTEGER PRIMARY KEY, user_id INTEGER, "
                           "message_text TEXT, is_ai_reply BOOLEAN, created_at DATETIME)")
        for user, ai in (("ig_1", False), ("ig_1", False), ("ig_1", True), ("ig_2", False)):
            await repo.log_message(user, "Salom", ai)
        assert await repo.delete_client_message("ig_1", lambda t: t == "Salom") == 1
        assert await repo.delete_client_message("ig_1", lambda t: t == "yoʻq") == 0
        rows = await (await conn.execute("SELECT id FROM message_logs ORDER BY id")).fetchall()
    assert [r[0] for r in rows] == [1, 3, 4]
