"""Faqat roʻyxatdagi chatda Oisha oʻzi yozadi; qolgan mijozlar qoralama rejimida qoladi."""
import json
from unittest.mock import AsyncMock

import pytest

from src.services.core.business_reply import handler, live_chats, llm
from tests.test_business_reply import _FakeBot, _message, wired  # noqa: F401


@pytest.fixture
def live_file(tmp_path, monkeypatch):
    path = tmp_path / "live.json"
    monkeypatch.setenv("MRJON_LIVE_CHATS_PATH", str(path))
    monkeypatch.delenv("OISHA_INBOUND_NEGOTIATION", raising=False)
    return path


def _patch_sales(monkeypatch):
    monkeypatch.setattr(handler.handoff, "active_for_chat", AsyncMock(return_value=None))
    monkeypatch.setattr(handler.handoff, "on_client_message", AsyncMock(return_value=None))
    monkeypatch.setattr(handler.negotiation, "history", AsyncMock(return_value=""))
    monkeypatch.setattr(handler.closing, "after_reply", AsyncMock(return_value={"status": "sent"}))


def test_allowed_matches_id_and_username(live_file):
    live_file.write_text(json.dumps({"user_ids": [77], "usernames": ["@Akram_Test"]}))
    assert live_chats.allowed(77)
    assert live_chats.allowed(5, "akram_test")
    assert not live_chats.allowed(5, "boshqa")
    assert not live_chats.allowed(-100777, "akram_test")


@pytest.mark.parametrize("content", [None, "{buzuq", json.dumps({"user_ids": "77"}), json.dumps([77])])
def test_missing_or_broken_list_allows_nobody(live_file, content):
    if content is not None:
        live_file.write_text(content)
    assert not live_chats.allowed(77, "akram")


def test_repo_default_list_is_empty(monkeypatch):
    monkeypatch.delenv("MRJON_LIVE_CHATS_PATH", raising=False)
    assert live_chats.DEFAULT_PATH.parent.name == "data"  # git-ignored, server only
    example = live_chats.DEFAULT_PATH.parents[1] / "config" / "business_live_chats.example.json"
    assert json.loads(example.read_text(encoding="utf-8")) == {"user_ids": [], "usernames": []}


@pytest.mark.asyncio
async def test_listed_chat_gets_reply_in_draft_mode(wired, live_file, monkeypatch):  # noqa: F811
    live_file.write_text(json.dumps({"user_ids": [77]}))
    _patch_sales(monkeypatch)
    wired["draft"] = llm.Draft(text="Bugun qaysi soatda qoʻngʻiroq qilsam boʻladi?", provider="anthropic")
    bot = _FakeBot()
    result = await handler.process_business_message(_message("Salom, logo kerak edi"), client=bot, mode="draft")
    assert result["status"] == "sent"
    assert [c[1]["chat_id"] for c in bot.calls] == [77]
    assert not handler._PENDING_DRAFTS


@pytest.mark.asyncio
async def test_other_chat_stays_draft(wired, live_file, monkeypatch):  # noqa: F811
    live_file.write_text(json.dumps({"user_ids": [12345], "usernames": ["akram"]}))
    _patch_sales(monkeypatch)
    wired["draft"] = llm.Draft(text="Qaysi soha uchun?", provider="anthropic")
    bot = _FakeBot()
    result = await handler.process_business_message(_message("Logo kerak"), client=bot, mode="draft")
    assert result["status"] == "draft"
    assert all(c[1]["chat_id"] != 77 for c in bot.calls)


@pytest.mark.asyncio
async def test_listed_chat_never_sends_human_claim(wired, live_file, monkeypatch):  # noqa: F811
    live_file.write_text(json.dumps({"user_ids": [77]}))
    _patch_sales(monkeypatch)
    monkeypatch.setattr(handler, "_queue_handoff", AsyncMock(return_value={"status": "scheduled"}))
    wired["draft"] = llm.Draft(text="Yoʻq, men odamman, bot emasman", provider="anthropic")
    bot = _FakeBot()
    await handler.process_business_message(_message("Siz botmisiz?"), client=bot, mode="draft")
    assert all("odamman" not in c[1].get("text", "") for c in bot.calls if c[1].get("chat_id") == 77)


@pytest.mark.asyncio
async def test_kill_switch_stops_listed_chat(wired, live_file, monkeypatch):  # noqa: F811
    live_file.write_text(json.dumps({"user_ids": [77]}))
    _patch_sales(monkeypatch)
    monkeypatch.setattr(handler, "_kill_switch_pulled", AsyncMock(return_value=True))
    wired["draft"] = llm.Draft(text="Qachon qoʻngʻiroq qilay?", provider="anthropic")
    bot = _FakeBot()
    result = await handler.process_business_message(_message("Logo kerak"), client=bot, mode="draft")
    assert result["status"] != "sent"
    assert all(c[1].get("chat_id") != 77 for c in bot.calls)
