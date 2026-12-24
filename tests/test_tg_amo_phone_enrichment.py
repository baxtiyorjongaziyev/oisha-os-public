"""Tests for chat-context phone enrichment into amoCRM contact cards."""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from src.services.core.crm.amocrm.chats import AmoCRMChatsMixin
from src.services.core.crm.tg_amo_bridge.automerge import TelegramDealAutoMerger
from tests.test_phone_hunter import FakePool


@pytest.fixture
def pool():
    db = FakePool()
    try:
        yield db
    finally:
        db.conn.close()


def _verified_readback(crm, store, pool, cid, lid):
    store._db.return_value = pool
    store.publish_phone = AsyncMock(return_value=True)
    crm.get_lead = AsyncMock(return_value={
        "id": lid, "status_id": 12, "_embedded": {"contacts": [{"id": cid}]},
    })
    before = crm.get_contact_details_async.return_value
    after = dict(before, custom_fields_values=[{
        "field_code": "PHONE", "values": [{"value": "+998500001005"}],
    }])
    crm.get_contact_details_async.side_effect = [before, after]


class _FakeChatsClient(AmoCRMChatsMixin):
    def __init__(self, details: dict | None = None, patch_status: int = 200):
        self.base_url = "https://example.amocrm.ru"
        self.access_token = "tok"
        self._contact_details_cache = {101: (9999999999.0, details)} if details else {}
        self._details = details
        self._patch_status = patch_status
        self.patched: list[tuple[str, dict]] = []

    async def get_contact_details_async(self, contact_id: int, *, cache_ttl_seconds: int = 300):
        return self._details

    async def _authed_request(self, request_fn, url: str, **kwargs):
        self.patched.append((url, kwargs.get("json", {})))
        resp = MagicMock()
        resp.status_code = self._patch_status
        return resp


@pytest.mark.asyncio
async def test_add_phone_to_contact_async_appends_and_preserves_existing():
    client = _FakeChatsClient(
        details={
            "id": 101,
            "custom_fields_values": [
                {"field_code": "PHONE", "values": [{"value": "+998901112233", "enum_code": "WORK"}]}
            ],
        }
    )
    ok = await client.add_phone_to_contact_async(101, "998500001005")
    assert ok is True
    assert len(client.patched) == 1
    url, payload = client.patched[0]
    assert url.endswith("/api/v4/contacts/101")
    vals = payload["custom_fields_values"][0]["values"]
    assert vals == [
        {"value": "+998901112233", "enum_code": "WORK"},
        {"value": "+998500001005", "enum_code": "MOB"},
    ]
    assert 101 not in client._contact_details_cache


@pytest.mark.asyncio
async def test_add_phone_to_contact_async_is_idempotent_when_phone_exists():
    client = _FakeChatsClient(
        details={
            "id": 101,
            "custom_fields_values": [
                {"field_code": "PHONE", "values": [{"value": "+998500001005", "enum_code": "MOB"}]}
            ],
        }
    )
    ok = await client.add_phone_to_contact_async(101, "+998 50 000 10 05")
    assert ok is True
    assert client.patched == []


@pytest.mark.asyncio
async def test_automerge_enriches_existing_contact_when_phone_shared_in_chat(pool):
    crm = MagicMock(spec=[])
    crm.find_contacts_by_phone_async = AsyncMock(return_value=[])
    crm.get_contact_chats = AsyncMock(
        return_value=[{"contact_id": 555, "entity_type": "lead", "entity_id": 777}]
    )
    crm.get_contact_details_async = AsyncMock(
        return_value={"id": 555, "name": "I.S", "custom_fields_values": []}
    )
    crm.add_phone_to_contact_async = AsyncMock(return_value=True)
    crm.add_lead_note_async = AsyncMock(return_value=True)

    store = MagicMock()
    store.get_chat_link = AsyncMock(
        return_value={"tg_user_id": 9001, "amo_chat_id": "chat-uuid-1", "phone": None}
    )
    store.upsert_chat_link = AsyncMock()
    _verified_readback(crm, store, pool, 555, 777)

    merger = TelegramDealAutoMerger(crm=crm, amojo=None, store=store)
    outcome = await merger.ensure_chat_linked_before_send(
        peer_id=9001,
        client_name="I.S",
        sender_phone=None,
        message_text="+998500001005 Shu nomerdan gaplashgandik",
        username="testovnaasss",
    )

    assert outcome.status == "phone_enriched"
    assert outcome.phone == "998500001005"
    assert outcome.target_contact_id == 555
    assert outcome.target_lead_id == 777
    crm.add_phone_to_contact_async.assert_awaited_once_with(555, "+998500001005")
    crm.add_lead_note_async.assert_awaited_once()
    store.publish_phone.assert_awaited_once_with(
        9001, store.get_chat_link.return_value, "998500001005", "testovnaasss", 555, 777,
    )


@pytest.mark.asyncio
async def test_automerge_enriches_contact_by_username_when_no_chat_id(pool):
    crm = MagicMock(spec=[])
    crm.find_contacts_by_phone_async = AsyncMock(return_value=[])
    crm.find_contacts_by_query_async = AsyncMock(
        return_value=[
            {
                "id": 888,
                "name": "I.S @testovnaasss",
                "custom_fields_values": [],
                "_embedded": {"leads": [{"id": 999}]},
            }
        ]
    )
    crm.get_contact_details_async = AsyncMock(
        return_value={"id": 888, "name": "I.S @testovnaasss", "custom_fields_values": []}
    )
    crm.add_phone_to_contact_async = AsyncMock(return_value=True)
    crm.add_lead_note_async = AsyncMock(return_value=True)

    store = MagicMock()
    store.get_chat_link = AsyncMock(return_value=None)
    store.upsert_chat_link = AsyncMock()
    _verified_readback(crm, store, pool, 888, 999)

    merger = TelegramDealAutoMerger(crm=crm, amojo=None, store=store)
    outcome = await merger.ensure_chat_linked_before_send(
        peer_id=9002,
        client_name="I.S",
        sender_phone=None,
        message_text="Mening raqamim +998500001005",
        username="testovnaasss",
    )

    assert outcome.status == "phone_enriched"
    assert outcome.target_contact_id == 888
    assert outcome.target_lead_id == 999
    crm.add_phone_to_contact_async.assert_awaited_once_with(888, "+998500001005")


@pytest.mark.asyncio
@pytest.mark.parametrize("details", [
    None, {}, {"id": 101}, {"id": 102, "custom_fields_values": []},
    {"id": 101, "is_deleted": True, "custom_fields_values": None},
    {"id": 101, "custom_fields_values": [{"field_code": "PHONE", "values": None}]},
    {"id": 101, "custom_fields_values": [{"field_code": "PHONE", "values": [{}]}]},
])
async def test_phone_append_never_patches_after_failed_or_incomplete_read(details):
    client = _FakeChatsClient(details=details)
    assert not await client.add_phone_to_contact_async(101, "998000000001")
    assert not client.patched


@pytest.mark.asyncio
@pytest.mark.parametrize("fields", [None, []])
async def test_phone_append_accepts_explicitly_empty_contact(fields):
    client = _FakeChatsClient(details={"id": 101, "custom_fields_values": fields})
    assert await client.add_phone_to_contact_async(101, "998000000001")
    assert len(client.patched) == 1
