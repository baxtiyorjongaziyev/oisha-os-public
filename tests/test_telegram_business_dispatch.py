import pytest

from src import api_server
from src.services.api_server.webhooks import process_telegram_ai_update


def test_bot_to_bot_is_disabled_in_production_by_default(monkeypatch):
    monkeypatch.setattr(api_server.settings, "TELEGRAM_BOT_TO_BOT_ENABLED", False)

    reason = api_server._bot2bot_skip_reason(
        {"id": 99, "is_bot": True},
        chat_id=77,
    )

    assert reason == "disabled"


def test_bot_to_bot_round_limit_is_conservative():
    assert api_server.BOT2BOT_MAX_ROUNDS == 1
    assert api_server.BOT2BOT_COOLDOWN_SEC == 300


def test_bot_to_bot_allows_one_round_then_rate_limits(monkeypatch):
    monkeypatch.setattr(api_server.settings, "TELEGRAM_BOT_TO_BOT_ENABLED", True)
    api_server._bot2bot_tracker.clear()
    from_user = {"id": 99, "is_bot": True}

    assert api_server._bot2bot_skip_reason(from_user, chat_id=77) == ""
    assert api_server._bot2bot_skip_reason(from_user, chat_id=77) == "rate_limit"


def test_business_loop_filter_skips_messages_sent_by_business_bot():
    reason = api_server._business_message_skip_reason(
        {
            "business_connection_id": "biz-1",
            "from": {"id": 42},
            "sender_business_bot": {"id": 99, "is_bot": True},
        }
    )

    assert reason == "sender_business_bot"


def test_business_loop_filter_skips_messages_from_other_bots(monkeypatch):
    monkeypatch.setattr(api_server.settings, "TELEGRAM_BOT_TO_BOT_ENABLED", False, raising=False)
    reason = api_server._business_message_skip_reason(
        {
            "business_connection_id": "biz-1",
            "from": {"id": 555, "is_bot": True, "username": "amobot"},
        }
    )

    assert reason == "sender_is_bot:disabled"


def test_business_loop_filter_rate_limits_enabled_bot_peers(monkeypatch):
    monkeypatch.setattr(api_server.settings, "TELEGRAM_BOT_TO_BOT_ENABLED", True, raising=False)
    msg = {
        "business_connection_id": "biz-2",
        "chat": {"id": 9001},
        "from": {"id": 556, "is_bot": True},
    }
    assert api_server._business_message_skip_reason(msg) == ""
    assert api_server._business_message_skip_reason(msg) == "sender_is_bot:rate_limit"


def test_business_loop_filter_skips_owner_authored_messages(monkeypatch):
    monkeypatch.setitem(
        api_server.api_state.business_connections,
        "biz-owner",
        {"user_id": 42, "user_name": "Owner", "can_reply": True},
    )
    monkeypatch.setattr(api_server.settings, "OWNER_ID", 0)

    reason = api_server._business_message_skip_reason(
        {
            "business_connection_id": "biz-owner",
            "from": {"id": 42},
        }
    )

    assert reason == "business_owner"


def test_business_loop_filter_allows_incoming_client_messages(monkeypatch):
    monkeypatch.setitem(
        api_server.api_state.business_connections,
        "biz-client",
        {"user_id": 42, "user_name": "Owner", "can_reply": True},
    )
    monkeypatch.setattr(api_server.settings, "OWNER_ID", 42)

    reason = api_server._business_message_skip_reason(
        {
            "business_connection_id": "biz-client",
            "from": {"id": 77},
        }
    )

    assert reason == ""


def test_business_loop_filter_skips_stale_backlog(monkeypatch):
    monkeypatch.setattr(api_server.settings, "OWNER_ID", 42)

    reason = api_server._business_message_skip_reason(
        {
            "business_connection_id": "biz-stale",
            "from": {"id": 77},
            "date": 1,
        }
    )

    assert reason == "stale_backlog"


@pytest.mark.asyncio
async def test_business_connection_update_stores_connection(monkeypatch):
    from src.api.routes.state import api_state

    monkeypatch.setattr(api_server.settings, "OWNER_ID", 42)  # only the owner enters this flow
    api_state.business_connections.pop("conn-1", None)

    result = await process_telegram_ai_update(
        {
            "update_id": 1,
            "business_connection": {"id": "conn-1", "user_id": 42, "is_enabled": True},
        }
    )

    assert result == {"ok": True, "handled": True, "update_type": "business_connection"}
    assert api_state.business_connections["conn-1"]["user_id"] == 42


@pytest.mark.asyncio
async def test_business_connection_update_removes_disabled_connection(monkeypatch):
    from src.api.routes.state import api_state

    monkeypatch.setattr(api_server.settings, "OWNER_ID", 42)  # only the owner enters this flow
    api_state.business_connections["conn-2"] = {"user_id": 42}

    result = await process_telegram_ai_update(
        {
            "update_id": 2,
            "business_connection": {"id": "conn-2", "user_id": 42, "is_enabled": False},
        }
    )

    assert result["handled"] is True
    assert "conn-2" not in api_state.business_connections


@pytest.mark.asyncio
async def test_business_message_skipped_by_loop_filter_is_not_replied_to(monkeypatch):
    monkeypatch.setattr(api_server.settings, "OWNER_ID", 42)

    result = await process_telegram_ai_update(
        {
            "update_id": 3,
            "business_message": {
                "business_connection_id": "conn-3",
                "from": {"id": 42},
                "chat": {"id": 42},
                "text": "salom",
            },
        }
    )

    assert result == {"handled": False, "reason": "business_owner"}


@pytest.mark.asyncio
async def test_business_message_is_queued_to_business_reply(monkeypatch):
    monkeypatch.setattr(api_server.settings, "OWNER_ID", 999)
    seen = []

    async def _fake_handle(message):
        seen.append(message)
        return {"ok": True, "handled": True, "update_type": "business_message", "queued": True}

    import src.services.core.business_reply as business_reply

    monkeypatch.setattr(business_reply, "handle_business_message", _fake_handle)

    result = await process_telegram_ai_update(
        {
            "update_id": 4,
            "business_message": {
                "business_connection_id": "conn-4",
                "from": {"id": 77},
                "chat": {"id": 77},
                "text": "Narxi qancha?",
            },
        }
    )

    assert result["queued"] is True
    assert seen and seen[0]["text"] == "Narxi qancha?"


@pytest.mark.asyncio
async def test_owner_business_message_is_recorded_for_history(monkeypatch):
    from src.services.core.business_reply import context as ctx_mod

    from src.api.routes.state import api_state

    monkeypatch.setattr(api_server.settings, "OWNER_ID", 42)
    monkeypatch.setitem(api_state.business_connections, "conn-6", {"user": {"id": 42}})
    ctx_mod._MEMORY.pop(55, None)

    result = await process_telegram_ai_update(
        {
            "update_id": 6,
            "business_message": {
                "business_connection_id": "conn-6",
                "from": {"id": 42},
                "chat": {"id": 55},
                "text": "Ertaga soat 3 da gaplashamiz",
            },
        }
    )

    assert result == {"handled": False, "reason": "business_owner"}
    assert ctx_mod._MEMORY[55][-1][1:] == ("Men", "Ertaga soat 3 da gaplashamiz")
