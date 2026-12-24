"""Synthetic sales conversations only."""
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from telethon.tl.types import InputPeerChannel, InputPeerUser, PeerUser

from src.services.core.chat_manager import phone_watch as watch

NOW = datetime(2026, 12, 20, 8, tzinfo=timezone.utc).timestamp()


def msg(text, out=False):
    return SimpleNamespace(raw_text=text, date=datetime.fromtimestamp(NOW - 1200, timezone.utc),
                           out=out, media=None, fwd_from=None, id=8)


def test_decision():
    ask = msg("Logotip qancha?")
    assert watch.decide([ask], False, NOW) == watch.ASK
    for history in ([msg("Salom")], [msg("kerak emas"), ask], [msg("OK", True), ask],
                    [msg("8600000000000000"), ask], [ask, msg("salom", True)]):
        assert not watch.decide(history, False, NOW)
    assert not watch.decide([ask], True, NOW)
    assert watch.decide([msg("90 000 00 00"), ask], False, NOW) == "+998900000000"


def test_claim(monkeypatch, tmp_path):
    monkeypatch.setenv("OISHA_CHAT_DB_PATH", str(tmp_path / "fake.db"))
    assert watch.claim(123)
    assert not watch.claim(123)


@pytest.mark.asyncio
async def test_save(monkeypatch):
    monkeypatch.setattr(watch, "PREVIOUS", {59900015})
    item = (123, 59900015, 345, NOW - 5000)
    monkeypatch.setattr(watch, "rows", AsyncMock(return_value=[item]))
    client = AsyncMock()
    client.get_input_entity.return_value = InputPeerUser(123, 7)
    client.get_messages.return_value = [msg("900000000")]
    crm = AsyncMock()
    empty = {"id": 345, "custom_fields_values": None}
    saved = {"id": 345, "custom_fields_values": [
        {"field_code": "PHONE", "values": [{"value": "+998900000000"}]}]}
    crm.get.side_effect = [empty, empty, saved, saved]
    await watch.process(crm, client, item, NOW)
    await watch.process(crm, client, item, NOW)
    crm.write.assert_awaited_once()
    client.send_message.assert_not_awaited()


def test_target():
    row = {"pipeline_id": 11162698, "created_at": NOW,
           "metadata": {"service": "amo.ext.32681154", "to": "123", "received_at": NOW},
           "_embedded": {"contacts": [{"id": 345}], "leads": [{"id": 789}]}}
    assert watch.target(row) == (123, 789, 345, NOW)
    assert not watch.target(dict(row, pipeline_id=1))
    assert not watch.target(dict(row, created_at=1))
    row["_embedded"]["contacts"].append({"id": 678})
    assert not watch.target(row)


@pytest.mark.asyncio
async def test_new_customer(monkeypatch, tmp_path):
    monkeypatch.setenv("OISHA_CHAT_DB_PATH", str(tmp_path / "synthetic.db"))
    item = (123, 789, 345, NOW - 5000)
    monkeypatch.setattr(watch, "rows", AsyncMock(return_value=[item]))
    client, crm = AsyncMock(), AsyncMock()
    crm.get.return_value = {"id": 345, "custom_fields_values": None}
    client.get_input_entity.return_value = InputPeerUser(123, 7)
    client.get_messages.return_value = [msg("Patentlash qancha?")]
    for _ in range(2):
        await watch.process(crm, client, item, NOW)
    entity = client.get_input_entity.return_value
    assert all(call.args[0] is entity for call in client.get_messages.await_args_list)
    client.send_message.assert_awaited_once_with(entity, watch.ASK, reply_to=8)
    client.get_dialogs.assert_not_awaited()
    crm.write.assert_not_awaited()


@pytest.mark.asyncio
async def test_excluded(monkeypatch):
    monkeypatch.setattr(watch, "is_private_contact", lambda **kw: True)
    client = AsyncMock()
    await watch.process(AsyncMock(), client, (123, 789, 345, NOW), NOW)
    client.get_input_entity.assert_not_awaited()
    client.get_dialogs.assert_not_awaited()
    client.get_messages.assert_not_awaited()



@pytest.mark.asyncio
async def test_one_dialog_refresh_for_a_cold_cycle(monkeypatch, caplog):
    from src.api.routes.state import api_state

    client = AsyncMock()
    first, second = InputPeerUser(123, 7), InputPeerUser(456, 8)
    cache = {}

    async def resolve(peer):
        assert isinstance(peer, PeerUser)
        if peer.user_id not in cache:
            raise ValueError("synthetic cache miss")
        return cache[peer.user_id]

    async def refresh(*, limit):
        assert 300 <= limit <= 500
        cache.update({123: first, 456: second})
        return []

    client.get_input_entity.side_effect = resolve
    client.get_dialogs.side_effect = refresh
    client.get_messages.return_value = []
    items = [(peer, peer + 1, peer + 2, NOW) for peer in (123, 456, 789)]
    monkeypatch.setattr("src.services.core.amocrm_mcp.client.ReadOnlyAmoClient", AsyncMock)
    monkeypatch.setattr(api_state, "user_client", client)
    monkeypatch.setattr(watch, "rows", AsyncMock(return_value=items))
    monkeypatch.setattr(watch, "time", SimpleNamespace(time=lambda: NOW))
    with caplog.at_level("INFO", logger=watch.__name__):
        await watch.run()
    client.get_dialogs.assert_awaited_once()
    assert [call.args[0] for call in client.get_messages.await_args_list] == [first, second]
    client.send_message.assert_not_awaited()
    assert "unresolved=1" in caplog.text
    assert "synthetic cache miss" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("peer", [InputPeerUser(124, 7), InputPeerChannel(123, 7), None])
async def test_unverified_peer_cannot_trigger_actions(peer):
    client, crm = AsyncMock(), AsyncMock()
    client.get_input_entity.return_value = peer
    await watch.process(crm, client, (123, 789, 345, NOW), NOW)
    client.get_messages.assert_not_awaited()
    client.send_message.assert_not_awaited()
    crm.write.assert_not_awaited()


@pytest.mark.asyncio
async def test_zero_is_not_a_telegram_user():
    client = AsyncMock()
    await watch.process(AsyncMock(), client, (0, 789, 345, NOW), NOW)
    client.get_input_entity.assert_not_awaited()
    client.get_messages.assert_not_awaited()


@pytest.mark.asyncio
async def test_contact_error_is_not_a_peer_miss():
    client, crm = AsyncMock(), AsyncMock()
    client.get_input_entity.return_value = InputPeerUser(123, 7)
    client.get_messages.return_value = [msg("Patentlash qancha?")]
    crm.get.return_value = {"id": 999, "custom_fields_values": None}
    with pytest.raises(ValueError, match="Contact mismatch"):
        await watch.process(crm, client, (123, 789, 345, NOW - 5000), NOW)
    client.get_dialogs.assert_not_awaited()
    client.send_message.assert_not_awaited()
    crm.write.assert_not_awaited()


@pytest.mark.asyncio
async def test_send_failure_never_restarts_the_workflow(monkeypatch, tmp_path):
    monkeypatch.setenv("OISHA_CHAT_DB_PATH", str(tmp_path / "synthetic.db"))
    item = (123, 789, 345, NOW - 5000)
    monkeypatch.setattr(watch, "rows", AsyncMock(return_value=[item]))
    client, crm = AsyncMock(), AsyncMock()
    crm.get.return_value = {"id": 345, "custom_fields_values": None}
    client.get_input_entity.return_value = InputPeerUser(123, 7)
    client.get_messages.return_value = [msg("Patentlash qancha?")]
    client.send_message.side_effect = ValueError("synthetic send failure")
    with pytest.raises(ValueError, match="synthetic send failure"):
        await watch.process(crm, client, item, NOW)
    await watch.process(crm, client, item, NOW)
    client.send_message.assert_awaited_once()
    client.get_dialogs.assert_not_awaited()
    crm.write.assert_not_awaited()
