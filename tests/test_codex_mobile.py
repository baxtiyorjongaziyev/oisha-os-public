"""Synthetic Telegram and Codex protocol fixtures. No sessions or network."""
import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from src.services.core.dispatcher import codex_mobile as mobile
from src.services.core.dispatcher import handlers_codex as handler


def message(text="/codex test", mid=1, **kwargs):
    values = {
        "from_user": SimpleNamespace(id=12, is_bot=False),
        "chat": SimpleNamespace(id=12, type="private"),
        "date": datetime.now(UTC), "text": text, "message_id": mid, "answer": AsyncMock(),
    }
    return SimpleNamespace(**{**values, **kwargs})


@pytest.mark.asyncio
@pytest.mark.parametrize("extra", [
    {"from_user": None}, {"from_user": SimpleNamespace(id=34, is_bot=False)},
    {"from_user": SimpleNamespace(id=12, is_bot=True)},
    {"chat": SimpleNamespace(id=12, type="group")},
    {"chat": SimpleNamespace(id=34, type="private")},
    {"sender_chat": object()}, {"business_connection_id": "test"},
    {"forward_origin": object()}, {"edit_date": object()}, {"via_bot": object()},
    {"text": "/codex@foreign_bot test"}, {"text": "/codexother"},
])
async def test_reject_untrusted(monkeypatch, extra):
    run = Mock()
    monkeypatch.setattr(mobile, "Task", run)
    m = message(**extra)
    await handler.OwnerCommands(12).handle(m)
    run.assert_not_called()
    m.answer.assert_not_awaited()


@pytest.mark.asyncio
async def test_owner_messages_and_replays(monkeypatch):
    task = SimpleNamespace(run=AsyncMock(return_value="<plain>"), stop=AsyncMock(return_value=True), uncertain=False)
    monkeypatch.setattr(mobile, "Task", lambda: task)
    commands = handler.OwnerCommands(12)
    m = message("/codex hello\nworld")
    await commands.handle(m)
    await commands.handle(m)
    await commands.handle(message(mid=2, date=datetime.fromtimestamp(0, UTC)))
    task.run.assert_awaited_once_with("hello\nworld")
    assert m.answer.await_args.args == ("<plain>",)
    assert m.answer.await_args.kwargs["parse_mode"] is None
    assert m.answer.await_args.kwargs["protect_content"]
    commands.active = task
    await commands.handle(message(mid=3))
    task.run.assert_awaited_once()
    await commands.handle(message("/codex stop", mid=4))
    task.stop.assert_awaited_once()


@pytest.mark.asyncio
async def test_lost_transport_blocks_second_turn_until_verified(monkeypatch):
    fake_service(monkeypatch)
    commands = handler.OwnerCommands(12)
    monkeypatch.setattr(mobile, "_answer", AsyncMock(side_effect=OSError))
    monkeypatch.setattr(mobile.Task, "stop", AsyncMock(side_effect=OSError))
    monkeypatch.setattr(mobile.Task, "running", AsyncMock(side_effect=[True, False]))
    await commands.handle(message())
    assert commands.active.uncertain
    await commands.handle(message(mid=2))
    mobile.Task.stop.assert_awaited_once()
    await commands.handle(message("/codex stop", mid=3))
    assert commands.active is None


@pytest.mark.asyncio
async def test_error_redaction_and_status(monkeypatch):
    commands = handler.OwnerCommands(12)
    monkeypatch.setattr(mobile.Task, "run", AsyncMock(side_effect=OSError("fake internal error")))
    m = message()
    await commands.handle(m)
    assert "internal" not in str(m.answer.await_args)
    assert commands.active is None
    monkeypatch.setattr(mobile, "relay_connected", AsyncMock(return_value=True))
    status = message("/codex status", mid=2)
    await commands.handle(status)
    assert "aloqa bor" in status.answer.await_args.args[0]


def fake_service(monkeypatch, profile="mobile"):
    ws = AsyncMock()
    thread = {"thread": {"id": "one"}, "cwd": mobile.WORKSPACE, "approvalPolicy": "never",
              "activePermissionProfile": {"id": profile}}
    item = {"threadId": "one", "turnId": "two", "item": {"type": "agentMessage", "text": "ok"}}
    ws.receive_json.side_effect = [
        {"id": "project/list", "result": {"data": [
            {"id": "other", "roots": [{"path": "/other"}]},
            {"id": "target", "roots": [{"path": mobile.WORKSPACE}]},
        ]}},
        {"id": "thread/start", "result": thread},
        {"id": "turn/start", "result": {"turn": {"id": "two"}}},
        {"method": "item/completed", "params": item},
        {"method": "item/completed", "params": {**item, "turnId": "other", "item": {}}},
        {"method": "item/completed", "params": {**item, "threadId": "other", "item": {}}},
        {"method": "turn/completed", "params": {"threadId": "one", "turn": {"status": "completed", "id": "two"}}},
    ]
    service = AsyncMock()
    service.__aenter__.return_value = ws
    monkeypatch.setattr(mobile, "_connect", lambda: service)
    return ws


@pytest.mark.asyncio
async def test_turn_scoped_to_workspace_and_thread(monkeypatch):
    ws = fake_service(monkeypatch)
    assert await mobile.Task().run("test") == "ok"
    _, start, turn = [call.args[0] for call in ws.send_json.await_args_list]
    assert start["params"]["projectId"] == "target"
    assert start["params"]["permissions"] == "mobile"
    assert start["params"]["approvalPolicy"] == "never"
    assert turn["params"]["threadId"] == "one"
    assert turn["params"]["input"][0]["text"] == "test"


@pytest.mark.asyncio
async def test_no_turn_if_profile_unexpected(monkeypatch):
    ws = fake_service(monkeypatch, "unexpected")
    with pytest.raises(mobile.Unavailable):
        await mobile.Task().run("test")
    assert [c.args[0]["method"] for c in ws.send_json.await_args_list] == ["project/list", "thread/start"]


@pytest.mark.asyncio
async def test_rejected_turn_does_not_block_later_commands(monkeypatch):
    ws = fake_service(monkeypatch)
    project, thread, *_ = list(ws.receive_json.side_effect)
    ws.receive_json.side_effect = [project, thread, {"id": "turn/start", "error": {"code": -1}}]
    commands = handler.OwnerCommands(12)
    await commands.handle(message())
    assert commands.active is None
    assert ws.send_json.await_count == 3


@pytest.mark.asyncio
async def test_interrupted_timeout(monkeypatch):
    fake_service(monkeypatch)
    task = mobile.Task()
    monkeypatch.setattr(mobile, "_answer", AsyncMock(side_effect=asyncio.TimeoutError))
    task.stop = AsyncMock()
    with pytest.raises(TimeoutError):
        await task.run("test")
    task.stop.assert_awaited_once()
