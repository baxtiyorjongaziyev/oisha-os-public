import pytest

from src.services.core.tool_registry import ToolRegistry
from src.services.proactive import reminders


class _Res:
    success = True
    group_message_id = 7


class _Telegram:
    tool_name = "telegram"

    def __init__(self):
        self.sent = []

    async def send_group_message(self, **kwargs):
        self.sent.append(kwargs)
        return _Res()


@pytest.mark.asyncio
async def test_falls_back_to_telegram_adapter(monkeypatch):
    monkeypatch.setattr(reminders, "notification_is_publishable", lambda text: True)
    registry = ToolRegistry()
    tool = _Telegram()
    registry.register("telegram", tool)
    result = await reminders._execute_telegram_notification(registry, group_id=-100, message="Eslatma")
    assert tool.sent and tool.sent[0]["chat_id"] == -100
    assert result.get("group_sent") is True or result.get("success") is True
