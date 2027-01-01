"""Synthetic paid-review requests and delivery evidence."""
from datetime import datetime
from types import SimpleNamespace

import pytest

from src.services.core.name_checks import collector, digest, job, mcp_reader
from tests.test_name_check_digest import EXPERT_CARD, GROUP, KAPPAN, FakeBot, FakeDB
from tests.test_name_check_mcp_reader import FakeUpstream

NOW = datetime.fromisoformat("2026-12-20T09:30:00+05:00")
PAYMENT = EXPERT_CARD.replace("Testmax | Bravo stroy", "Bòltağ")


@pytest.fixture
def archived(monkeypatch):
    class Reader(FakeUpstream):
        title = "BÖLTAĞ | Jon Branding"

        async def call_tool(self, name, args):
            if name == "get_common_chats" and self.title:
                text = f"Chat ID: -71, Title: {self.title}, Type: Group (Basic)"
                return SimpleNamespace(content=[SimpleNamespace(text=text)])
            return await super().call_tool(name, args)

    upstream = Reader({
        "list_chats": [],
        "search_messages": [
            {"id": 11, "date": "2026-12-16", "text": PAYMENT},
            {"id": 12, "date": "2026-12-19", "text": PAYMENT},
        ],
        "get_history": [{
            "id": 21, "date": "2026-12-17", "sender_id": KAPPAN,
            "media": "document: Böltağ - ekspert tekşiruvi.pdf",
        }],
    })
    monkeypatch.setattr(mcp_reader, "_kappan_id", lambda: KAPPAN)
    monkeypatch.setattr(collector, "_staff_ids", lambda _: {KAPPAN})

    monkeypatch.setattr(collector, "load_seed", list)
    monkeypatch.setattr(job, "group_pending", _no_group)
    return upstream


async def _no_group(*args):
    return []


@pytest.mark.parametrize("text", [
    "Xulosa hali tayyor emas", "Xulosa ertaga", "Xulosa yuborilmadi", "Xulosa chiqdi?",
    "Xulosa ijobiy emas", "Xulosa chiqdi deb aytmadim", "Xulosa ijobiy boʻlsa",
])
def test_mentions_do_not_prove_delivery(text):
    assert not collector.is_result_message(SimpleNamespace(message=text))


@pytest.mark.parametrize("text", [
    "Ekspert xulosasi natijasi chiqdi", "Xulosani yubordim.", "Xulosa: ijobiy",
])
def test_only_affirmative_expert_text_counts(text):
    msg = SimpleNamespace(message=text)
    assert collector.is_result_message(msg)
    assert not collector.is_result_message(msg, text_ok=False)
    msg.voice = True
    assert not collector.is_result_message(msg)


async def test_review_named_file_from_verified_staff_requires_exact_group(archived, monkeypatch):
    monkeypatch.setattr(collector, "_staff_ids", lambda _: {KAPPAN, 123})
    archived.by_tool["get_history"][0].update(sender_id=123, media="document: xulosa.pdf")
    reader = mcp_reader.McpTelegramReader(archived)
    pending, answered = await job._collect(reader, FakeDB(), NOW)
    assert answered == {"exp:11"} and [item.key for item in pending] == ["exp:12"]
    archived.title = "Böltağ Plus"
    _, answered = await job._collect(reader, FakeDB(), NOW)
    assert not answered


async def test_failed_history_defers_only_affected_requests_and_retries(archived, monkeypatch):
    archived.by_tool["search_messages"].append({
        "id": 13, "date": "2026-12-18", "text": PAYMENT.replace("Bòltağ", "Unrelated"),
    })
    reader = mcp_reader.McpTelegramReader(archived)
    db = FakeDB()

    async def unavailable(chat, limit):
        raise mcp_reader.McpReadError("history unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(reader, "history", unavailable)
        pending, answered = await job._collect(reader, db, NOW)
        assert [item.key for item in pending] == ["exp:13"]
        assert not answered and not await digest.get_done(db)
    pending, answered = await job._collect(reader, db, NOW)
    assert answered == {"exp:11"}
    assert [item.key for item in pending] == ["exp:13", "exp:12"]


async def test_positive_result_in_second_group_survives_first_read_failure(archived, monkeypatch):
    archived.by_tool["list_chats"] = [{"chat_id": -72, "title": archived.title}]
    reader = mcp_reader.McpTelegramReader(archived)
    history = reader.history

    async def partial(chat, limit):
        if chat == -71:
            raise mcp_reader.McpReadError("history unavailable")
        return await history(chat, limit)

    monkeypatch.setattr(reader, "history", partial)
    pending, answered = await job._collect(reader, FakeDB(), NOW)
    assert answered == {"exp:11"}
    assert not pending


async def test_archived_report_survives_disappearing_dialog_without_hiding_later_request(archived):
    db = FakeDB()
    reader = mcp_reader.McpTelegramReader(archived)
    pending, _ = await job._collect(reader, db, NOW)
    assert [item.key for item in pending] == ["exp:12"]
    assert set(await digest.get_done(db)) == {"exp:11"}
    archived.title = ""
    pending, _ = await job._collect(reader, db, NOW)
    assert [item.key for item in pending] == ["exp:12"]


@pytest.mark.parametrize("title, file", [
    ("Böltağ Plus", "Böltağ - ekspert tekshiruvi.pdf"),
    ("Böltağ", "Böltağ - patent.pdf"),
    ("Böltağ", "Böltağ Plus - ekspert tekshiruvi.pdf"),
    ("Böltağ", "invoice.pdf"),
])
async def test_unrelated_pdf_never_enters_completion_state(archived, title, file):
    archived.title = title
    archived.by_tool["get_history"][0]["media"] = f"document: {file}"
    db = FakeDB()
    pending, _ = await job._collect(mcp_reader.McpTelegramReader(archived), db, NOW)
    assert pending and not await digest.get_done(db)


async def test_state_failure_defers_digest_instead_of_resurfacing_completed_requests(archived, monkeypatch):
    async def pick(_):
        return mcp_reader.McpTelegramReader(archived)

    monkeypatch.setattr(job, "pick_reader", pick)
    bot, db = FakeBot(), FakeDB()
    db.s[digest.DONE_KEY] = "broken"
    assert not await job.run_name_check_digest(now=NOW, userbot=None, bot=bot, db=db)
    assert bot.sent == [] and db.s[digest.DONE_KEY] == "broken"
    db.s[digest.DONE_KEY] = {"exp:11": {}}
    assert await job.run_name_check_digest(now=NOW, userbot=None, bot=bot, db=db)
    assert await digest.load_message(db, GROUP, 555) == {"keys": ["exp:12"]}
