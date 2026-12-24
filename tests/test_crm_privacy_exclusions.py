"""Synthetic identities only; no real family data belongs in tests."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.services.core.crm.tg_amo_bridge import accounts, inbound


@pytest.mark.asyncio
@pytest.mark.parametrize("out", [False, True])
async def test_private_peer_never_reaches_crm_or_media(tmp_path, monkeypatch, out):
    path = tmp_path / "privacy.json"
    path.write_text(json.dumps({"user_ids": [424242]}))
    monkeypatch.setenv("CRM_PRIVACY_EXCLUSIONS_PATH", str(path))
    monkeypatch.setattr(inbound, "_ECHO_GRACE_SECONDS", 0)
    peer = SimpleNamespace(id=424242, first_name="Synthetic", phone=None, username=None)
    event = SimpleNamespace(
        is_private=True, out=out, chat_id=424242,
        message=SimpleNamespace(id=1, raw_text="Synthetic private text"),
        get_sender=AsyncMock(return_value=peer), get_chat=AsyncMock(return_value=peer),
    )
    amojo, store, merger = AsyncMock(), AsyncMock(), AsyncMock()
    store.has_tg_msg.return_value = False
    prepare = AsyncMock(return_value=(None, "Synthetic private text"))
    monkeypatch.setattr(inbound, "_prepare_media_payload", prepare)
    result = await inbound.handle_message(
        event, accounts.Account("test", "Test", "test", lambda: None),
        amojo, store, merger=merger,
    )
    assert result is False
    amojo.send_event.assert_not_awaited()
    merger.ensure_chat_linked_before_send.assert_not_awaited()
    prepare.assert_not_awaited()


def test_normalized_identity_and_live_reload(tmp_path, monkeypatch):
    from src.services.core.crm.privacy_exclusions import is_private_contact
    path = tmp_path / "privacy.json"
    monkeypatch.setenv("CRM_PRIVACY_EXCLUSIONS_PATH", str(path))
    path.write_text(json.dumps({"phones": ["+999 12-345"], "usernames": ["@Synthetic"]}))
    assert is_private_contact(phone="99912345")
    assert is_private_contact(username="SYNTHETIC")
    assert not is_private_contact(user_id=123)
    path.write_text(json.dumps({"user_ids": [123]}))
    assert is_private_contact(user_id=123)
    assert not is_private_contact(username="Synthetic")


def test_broken_config_fails_closed(tmp_path, monkeypatch):
    from src.services.core.crm.privacy_exclusions import is_private_contact
    path = tmp_path / "privacy.json"
    monkeypatch.setenv("CRM_PRIVACY_EXCLUSIONS_PATH", str(path))
    assert is_private_contact(user_id=123)
    path.write_text("{broken")
    assert is_private_contact(user_id=123)


@pytest.mark.asyncio
async def test_privacy_checked_before_negative_cache(tmp_path, monkeypatch):
    from src.services.core.crm.non_client_filter import (
        _set_cache, is_sender_marked_as_non_client, is_lead_marked_as_non_client,
    )
    path = tmp_path / "privacy.json"
    path.write_text(json.dumps({"user_ids": [424242], "lead_ids": [777]}))
    monkeypatch.setenv("CRM_PRIVACY_EXCLUSIONS_PATH", str(path))
    _set_cache("sender_424242", False, "")
    _set_cache("lead_777", False, "")
    assert await is_sender_marked_as_non_client(None, user_id=424242) == (True, "privacy_exclusion")
    assert await is_lead_marked_as_non_client(None, 777) == (True, "privacy_exclusion")


@pytest.mark.asyncio
async def test_reconciler_cannot_relink_private_chat(tmp_path, monkeypatch):
    from src.services.core.crm.tg_amo_bridge.automerge import TelegramDealAutoMerger
    path = tmp_path / "privacy.json"
    path.write_text(json.dumps({"user_ids": [424242], "phones": ["99912345"]}))
    monkeypatch.setenv("CRM_PRIVACY_EXCLUSIONS_PATH", str(path))
    crm, store = AsyncMock(), AsyncMock()
    merger = TelegramDealAutoMerger(crm, AsyncMock(), store)
    outcome = await merger.ensure_chat_linked_before_send(peer_id=424242, client_name="Synthetic")
    assert outcome.reason == "privacy_exclusion"
    assert await merger.execute_decision(None, phone="99912345") == "skipped"
    assert not crm.mock_calls
    assert not store.mock_calls


@pytest.mark.asyncio
async def test_hidden_profile_phone_stops_before_linking(tmp_path, monkeypatch):
    from src.services.core.crm.tg_amo_bridge.automerge import TelegramDealAutoMerger
    path = tmp_path / "privacy.json"
    path.write_text(json.dumps({"phones": ["99912345"]}))
    monkeypatch.setenv("CRM_PRIVACY_EXCLUSIONS_PATH", str(path))
    crm, store = AsyncMock(), AsyncMock()
    store.get_chat_link.return_value = None
    merger = TelegramDealAutoMerger(crm, AsyncMock(), store)
    merger.resolve_client_phone = AsyncMock(return_value=("99912345", "oisha_db"))
    outcome = await merger.ensure_chat_linked_before_send(peer_id=123, client_name="Synthetic")
    assert outcome.reason == "privacy_exclusion"
    crm.find_contacts_by_phone_async.assert_not_awaited()
    crm.link_chat_to_contact.assert_not_awaited()
    store.upsert_chat_link.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("out", [False, True])
async def test_private_merger_outcome_stops_entire_bridge(tmp_path, monkeypatch, out):
    path = tmp_path / "privacy.json"
    path.write_text("{}")
    monkeypatch.setenv("CRM_PRIVACY_EXCLUSIONS_PATH", str(path))
    monkeypatch.setattr(inbound, "_ECHO_GRACE_SECONDS", 0)
    peer = SimpleNamespace(id=123, first_name="Synthetic", phone=None, username=None)
    event = SimpleNamespace(is_private=True, chat_id=123, out=out,
        message=SimpleNamespace(id=99, raw_text="Synthetic"),
        get_sender=AsyncMock(return_value=peer), get_chat=AsyncMock(return_value=peer))
    merger, amojo, store = AsyncMock(), AsyncMock(), AsyncMock()
    store.has_tg_msg.return_value = False
    merger.ensure_chat_linked_before_send.return_value = SimpleNamespace(reason="privacy_exclusion", phone="")
    prepare = AsyncMock()
    monkeypatch.setattr(inbound, "_prepare_media_payload", prepare)
    assert not await inbound.handle_message(event, accounts.Account("test", "Test", "test", lambda: None), amojo, store, merger=merger)
    amojo.send_event.assert_not_awaited()
    prepare.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("side", ["source", "target"])
@pytest.mark.parametrize("kind", ["lead", "contact"])
async def test_private_merge_crm_identity_never_reaches_executor(tmp_path, monkeypatch, side, kind):
    from src.services.core.crm.tg_amo_bridge import automerge
    path = tmp_path / "privacy.json"
    path.write_text(json.dumps({f"{kind}_ids": [777]}))
    monkeypatch.setenv("CRM_PRIVACY_EXCLUSIONS_PATH", str(path))
    execute = AsyncMock()
    monkeypatch.setattr(automerge, "execute_pair_decision", execute)
    decision = SimpleNamespace(**{f"{side}_{kind}_id": 777})
    merger = automerge.TelegramDealAutoMerger(AsyncMock(), AsyncMock(), AsyncMock())
    assert await merger.execute_decision(decision, phone="99999999") == "skipped"
    execute.assert_not_awaited()
