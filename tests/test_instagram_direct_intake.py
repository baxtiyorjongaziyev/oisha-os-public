"""Synthetic Instagram and amoCRM deliveries. No live credentials or HTTP."""
import asyncio
import json
import time
from copy import deepcopy
from unittest.mock import AsyncMock, Mock

import pytest

from src.services.core.crm.amocrm_pipeline_config import (
    SALES_NEW_STATUS_ID,
    SALES_PIPELINE_ID,
)
from src.services.core.instagram import direct_events as events
from src.services.core.instagram import direct_intake as intake
from src.services.core.instagram import direct_sources as source
from src.services.core.leads.hunter import HunterWriter
from tests.test_hunter_writer import MemPool

PHONE = "+998901234567"
SECOND = "+998931112233"


@pytest.mark.parametrize("raw,expected", [
    ("Telefonim +998 (90) 123-45-67", PHONE), ("90 123 45 67", PHONE),
    ("raqamim 901234567", PHONE), ("+998901234567", PHONE), ("998901234567", PHONE),
    ("https://wa.me/998901234567", PHONE), ("+1 202 555 0132", "+12025550132"),
    ("Narxi 90 000 0000", ""), ("Kabinet kodi 901234567", ""),
    ("ID 901234567", ""), ("901234567 soʻm", ""), ("8600 9012 3456 7890", ""),
    ("https://example.com/901234567", ""), ("+998 12 345 67 89", ""),
    ("+9989012345678", ""), ("901234567, 931112233", ""), ("", ""),
    ("Telefon qilmang 901234567", ""), ("@client901234567", ""),
])
def test_phone(raw, expected):
    assert source.phone(raw) == expected


def example(**metadata):
    return {
        "uid": "synthetic-1", "category": "chats", "pipeline_id": SALES_PIPELINE_ID,
        "created_at": int(time.time()) - 120, "source_name": "Instagram Direct",
        "_embedded": {"contacts": [{"id": 41}], "leads": [{"id": 51}]},
        "metadata": {"origin": {"chat_id": "chat-1"}, "client": {"username": "demo.test"},
                     "service": "instagram", "last_message_text": "Salom", **metadata},
    }


class CRM:
    def __init__(self):
        self.rows = [example()]
        self.contact = {"id": 41, "name": "Synthetic", "custom_fields_values": None,
                        "_embedded": {"leads": [{"id": 51}]}}
        self.writes = []
        self.status = 1
        self.amo = Mock()
        self.amo.get_lead_notes = None

    async def get(self, path, params=None):
        if path == "/api/v4/leads/unsorted":
            return {"_embedded": {"unsorted": deepcopy(self.rows)}}
        if path == "/api/v4/contacts":
            return {"_embedded": {"contacts": [deepcopy(self.contact)]}}
        if path == "/api/v4/contacts/41":
            return deepcopy(self.contact)
        if path == "/api/v4/leads/51":
            return {"id": 51, "status_id": self.status, "pipeline_id": SALES_PIPELINE_ID,
                    "_embedded": {"contacts": [{"id": 41}]}}
        raise AssertionError(path)

    async def write(self, method, path, data):
        assert method == "PATCH" and path == "/api/v4/contacts/41"
        self.writes.append("phone")
        self.contact.update(data)
        return {"id": 41}

    async def accept(self, uid):
        assert uid == "synthetic-1" and self.rows
        self.writes.append("accept")
        self.status = SALES_NEW_STATUS_ID
        return self.rows.pop()

    def numbers(self):
        return [v["value"] for f in self.contact["custom_fields_values"] or [] for v in f["values"]]


def on_card(*phones):
    return {"custom_fields_values": [{"field_code": "PHONE", "values": [{"value": p} for p in phones]}]}


@pytest.fixture
def service(monkeypatch, tmp_path):
    monkeypatch.setattr(intake, "_retry_after", {})
    monkeypatch.setenv("OISHA_CHAT_DB_PATH", str(tmp_path / "chat.db"))
    monkeypatch.setattr(intake, "exact_contact", Mock(return_value=None))
    monkeypatch.setattr(intake, "is_excluded_phone", lambda p: False)
    crm = CRM()
    graph = Mock(configured=True, instagram_account_id="111")
    graph._get_json.return_value = {"ok": True, "business_discovery": {
        "username": "demo.test", "biography": "📱 +998 (90) 123 45 67"}}
    pool = MemPool()
    yield intake.DirectIntake(crm, HunterWriter(crm.amo, pool), graph)
    pool.conn.close()


@pytest.mark.asyncio
async def test_bio_accept_then_second_direct_preserves_history(service):
    crm = service.crm
    await service.run()
    assert crm.writes == ["phone", "accept"] and crm.numbers() == [PHONE]
    assert await service.writer._known_lead(["phone:" + PHONE]) == 51
    assert "business_discovery.username(demo.test)" in str(service.graph._get_json.call_args)
    events.record_crm(message(SECOND))
    await service.run()
    await service.run()
    assert crm.writes == ["phone", "accept", "phone"] and crm.numbers() == [PHONE, SECOND]


def message(text, *, chat="chat-1", author="external", origin="instagram", cid=41):
    data = {"id": "synthetic-msg", "chat_id": chat, "contact_id": str(cid), "origin": origin,
            "text": text, "created_at": str(int(time.time())), "author": {"type": author}}
    return {"message": {"add": [data]}}


@pytest.mark.asyncio
async def test_phone_without_name_beats_bio_and_needs_no_meta(service):
    service.crm.rows[0] = example(client={}, last_message_text="Tel: 90 123 45 67")
    service.graph.configured = False
    await asyncio.gather(service.run(), service.run())
    assert service.crm.writes == ["phone", "accept"] and service.crm.numbers() == [PHONE]
    service.graph._get_json.assert_not_called()


@pytest.mark.asyncio
async def test_message_in_middle_form_payload(service):
    msg = message(SECOND)["message"]["add"][0]
    form = {f"message[add][2][{k}]": v for k, v in msg.items() if k != "author"}
    form["message[add][2][author][type]"] = "external"
    events.record_crm(form)
    await service.run()
    assert service.crm.numbers() == [SECOND]


@pytest.mark.asyncio
async def test_meta_message_matches_only_by_sender(service):
    service.crm.rows[0] = example(client={"igsid": "1234"})
    service.graph.configured = False
    events.record_meta("1234", "Tel 90-123-45-67")
    await service.run()
    assert service.crm.numbers() == [PHONE]
    assert await service.writer._known_lead(["ext:ig:1234"]) == 51


@pytest.mark.asyncio
async def test_no_unsafe_fallback(service):
    service.graph._get_json.return_value = {"ok": False}
    for kw in ({"chat": "wrong"}, {"author": "user"}, {"origin": "telegram"}, {"cid": 52}):
        events.record_crm(message(SECOND, **kw))
    events.record_meta("9876", SECOND)
    await service.run()
    assert not service.crm.writes
    service.crm.rows[0]["metadata"]["last_message_text"] = SECOND
    await service.run()
    assert service.crm.numbers() == [SECOND]


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["pipeline", "source", "many", "private", "blocked", "duplicate",
                                    "existing", "refusal", "wrong_profile", "stale", "not_client"])
async def test_guards(service, reason, monkeypatch):
    row = service.crm.rows[0]
    if reason == "pipeline":
        row["pipeline_id"] = 2
    if reason == "source":
        row["metadata"]["service"] = "telegram"
    if reason == "many":
        row["_embedded"]["contacts"].append({"id": 42})
    if reason == "private":
        monkeypatch.setattr(intake, "is_private_contact", lambda **kw: True)
    if reason == "blocked":
        monkeypatch.setattr(intake, "is_excluded_phone", lambda p: True)
    if reason == "duplicate":
        intake.exact_contact.return_value = {"id": 100}
    if reason == "existing":
        service.crm.contact.update(on_card(SECOND), _embedded={"leads": [{"id": 51}, {"id": 52}]})
    if reason == "refusal":
        row["metadata"]["last_message_text"] = "Iltimos telefon qilmang"
    if reason == "wrong_profile":
        service.graph._get_json.return_value["business_discovery"]["username"] = "somebody"
    if reason == "stale":
        old = service.crm.get
        async def changed(path, params=None):
            data = await old(path, params)
            if path.endswith("/unsorted"):
                service.crm.rows.clear()
            return data
        service.crm.get = changed
    if reason == "not_client":
        service.crm.contact["name"] = "Mijoz emas"
    await service.run()
    assert service.crm.writes == []


@pytest.mark.asyncio
async def test_patch_requires_readback_and_retry_is_safe(service):
    service.crm.rows[0] = example(last_message_text=PHONE)
    original = service.crm.write
    service.crm.write = AsyncMock(return_value={"id": 41})
    await service.run()
    assert service.crm.write.await_count == 1 and not service.crm.writes
    service.crm.write = original
    await service.run()
    assert service.crm.writes == ["phone", "accept"]


@pytest.mark.asyncio
async def test_contact_im_profile_wa_but_never_display_name(service):
    service.crm.rows[0] = example(client={"name": "@demo.test"}, **{"from": "@demo.test", "to": "1234"})
    await service.run()
    assert not service.crm.writes
    service.crm.contact["custom_fields_values"] = [
        {"field_code": "IM", "values": [{"enum_code": "INSTAGRAM", "value": "@demo.test"}]}]
    intake._retry_after.clear()
    service.graph._get_json.return_value["business_discovery"].update(biography="", website="https://wa.me/998901234567")
    await service.run()
    assert service.crm.numbers() == [PHONE]


@pytest.mark.asyncio
async def test_long_list_of_numbers_does_not_fall_back_to_profile(service):
    text = f"{PHONE}, {SECOND}, 90 000 12 34, 91 000 12 34"
    service.crm.rows[0] = example(last_message_text=text)
    await service.run()
    events.record_crm(message(text))
    await service.run()
    assert not service.crm.writes


@pytest.mark.asyncio
async def test_two_numbers_in_one_message_are_both_saved(service):
    service.graph.configured = False
    events.record_crm(message(f"{PHONE} Ali\n{SECOND} Vali"))
    await service.run()
    await service.run()
    assert service.crm.writes == ["phone", "accept", "phone"]
    assert service.crm.numbers() == [PHONE, SECOND]
    values = service.crm.contact["custom_fields_values"][0]["values"]
    assert [v["enum_code"] for v in values] == ["WORK", "WORK"]
    assert not events.pending()


@pytest.mark.asyncio
async def test_second_number_of_another_client_is_skipped(service):
    intake.exact_contact.side_effect = lambda amo, n: {"id": 100} if n == SECOND else None
    events.record_crm(message(f"{PHONE}, {SECOND}"))
    await service.run()
    assert service.crm.numbers() == [PHONE] and service.crm.status == SALES_NEW_STATUS_ID


@pytest.mark.asyncio
async def test_extra_number_is_retried_after_an_interruption(service):
    original = service.crm.write
    async def flaky(method, path, data):
        if len(data["custom_fields_values"][0]["values"]) == 2 and not interrupted:
            interrupted.append(1)
            raise TimeoutError
        return await original(method, path, data)
    interrupted = []
    service.crm.write = flaky
    events.record_crm(message(f"{PHONE}, {SECOND}"))
    await service.run()
    assert service.crm.numbers() == [PHONE] and events.pending()
    await service.run()
    assert service.crm.numbers() == [PHONE, SECOND] and not events.pending()


@pytest.mark.asyncio
async def test_chat_with_a_phone_on_its_card_leaves_unsorted(service):
    service.crm.contact.update(on_card(SECOND))
    await service.run()
    assert service.crm.writes == ["accept"] and service.crm.numbers() == [SECOND]
    service.graph._get_json.assert_not_called()


@pytest.mark.asyncio
async def test_new_number_is_added_next_to_the_phone_on_the_card(service):
    service.crm.contact.update(on_card(SECOND))
    events.record_crm(message(PHONE))
    await service.run()
    assert service.crm.writes == ["phone", "accept"] and service.crm.numbers() == [SECOND, PHONE]
    assert await service.writer._known_lead(["phone:" + PHONE]) == 51  # the DM card looks the deal up by this phone


@pytest.mark.asyncio
async def test_unconfirmed_extra_number_keeps_the_message(service):
    original = service.crm.write
    async def lost(method, path, data):
        if len(data["custom_fields_values"][0]["values"]) == 1 or done:
            return await original(method, path, data)
        done.append(1)
        return {"id": 41}
    done = []
    service.crm.write = lost
    events.record_crm(message(f"{PHONE}, {SECOND}"))
    await service.run()
    assert service.crm.numbers() == [PHONE] and events.pending()
    await service.run()
    assert service.crm.numbers() == [PHONE, SECOND] and not events.pending()


def test_unsent_message_with_two_numbers_leaves_no_phone(service):
    from src.services.core.chat_manager import store
    from src.services.core.instagram import dm_unsend

    text = f"{PHONE}, {SECOND}"
    store.record_message("instagram", "1234", text)
    events.record_meta("1234", text)
    assert events.pending()
    assert dm_unsend._erase_chat("1234", dm_unsend.digest(text)) == 1
    assert not events.pending()


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["private", "blocked", "staff", "invalid", "refused", "unavailable"])
async def test_phone_on_the_card_keeps_the_guards(service, reason, monkeypatch):
    from src.services.core.crm import team_roster

    service.graph.configured = False
    service.crm.contact.update(on_card("12" if reason == "invalid" else SECOND))
    if reason == "private":
        monkeypatch.setattr(intake, "is_private_contact", lambda **kw: kw.get("phone") == SECOND)
    if reason == "blocked":
        monkeypatch.setattr(intake, "is_excluded_phone", lambda p: p == SECOND)
    if reason == "staff":
        monkeypatch.setattr(team_roster, "find_staff", lambda p: {"name": "Synthetic"})
    if reason == "refused":
        events.record_crm(message("Telefon qilmang"))
    if reason == "unavailable":
        monkeypatch.setattr(intake, "saved_numbers", AsyncMock(side_effect=TimeoutError))
    await service.run()
    assert not service.crm.writes


@pytest.mark.asyncio
async def test_known_identity_does_not_follow_reassigned_contact(service):
    service.crm.rows[0] = example(client={"igsid": "1234"}, last_message_text=PHONE)
    await service.run()
    events.record_meta("1234", SECOND)
    service._lead = AsyncMock(return_value={"id": 51, "status_id": SALES_NEW_STATUS_ID,
                                           "pipeline_id": SALES_PIPELINE_ID,
                                           "_embedded": {"contacts": [{"id": 42}]}})
    service._save = AsyncMock(return_value=True)
    await service.run()
    service._save.assert_not_awaited()


@pytest.mark.asyncio
async def test_ambiguous_accept_reconciled_by_readback(service):
    real = service.crm.accept
    async def interrupted(uid):
        await real(uid)
        raise TimeoutError
    service.crm.accept = interrupted
    await service.run()
    await service.run()
    assert service.crm.writes == ["phone", "accept"]
    assert await service.writer._known_lead(["direct:chat:41:chat-1"]) == 51


@pytest.mark.asyncio
async def test_webhook_receipts_require_secret(service, monkeypatch):
    from src.api.routes import amocrm_receipt
    from src.services.core.crm.parallel import runtime

    monkeypatch.setattr(runtime, "nudge", Mock())
    await amocrm_receipt.record_delivery(message(PHONE), False)
    assert events.pending() == []
    await amocrm_receipt.record_delivery(message(PHONE), True)
    assert [e.number for e in events.pending()] == [PHONE]


@pytest.mark.asyncio
async def test_subscribe_preserves_existing_actions_and_verifies():
    from src.services.core.instagram.direct_subscription import ensure_messages

    url = "https://oisha.jonbranding.uz/webhook/amocrm?token=synthetic"
    state = {"destination": url, "settings": ["add_lead", "update_lead"], "disabled": False}
    requests = []
    async def send(method, path, **kwargs):
        assert path == "/api/v4/webhooks"
        if method.__name__ == "post":
            requests.append(kwargs["json"])
            state.update(kwargs["json"])
            return {}
        return {"_embedded": {"webhooks": [deepcopy(state)]}}
    crm = Mock(_send=send)
    assert not await ensure_messages(crm, "wrong")
    assert await ensure_messages(crm, "synthetic")
    assert await ensure_messages(crm, "synthetic")
    assert requests == [{"destination": url, "settings": ["add_lead", "update_lead", "add_message"]}]
    state["disabled"] = True
    assert not await ensure_messages(crm, "synthetic")


@pytest.mark.asyncio
async def test_meta_user_id_and_profile_must_agree(service):
    service.crm.rows[0] = example(client={"igsid": "1234", "username": "demo.test"})
    service.graph._get_json.return_value = {"ok": True, "id": "1234", "username": "another"}
    await service.run()
    assert not service.crm.writes
    assert service.graph._get_json.call_count == 1


@pytest.mark.asyncio
async def test_accept_is_one_fixed_post_without_public_mcp_write_permission():
    from src.services.core.amocrm_mcp.client import write_allowed

    client = intake.DirectCRM(Mock())
    client._send = AsyncMock(return_value=example())
    path = "/api/v4/leads/unsorted/synthetic-1/accept"
    await client.accept("synthetic-1")
    client._send.assert_awaited_once_with(intake.requests.post, path,
                                          json={"status_id": SALES_NEW_STATUS_ID}, idempotent=False)
    assert not write_allowed("POST", path)
    with pytest.raises(ValueError):
        await client.accept("../contacts")
    assert client._send.await_count == 1


@pytest.mark.asyncio
async def test_no_autonomous_create_before_the_crm_card_arrives(service, monkeypatch):
    from src import database_pool
    from src.services.core.instagram import lead_qualifier, leadgen_router

    monkeypatch.setattr(database_pool, "db_pool", service.writer.pool)
    monkeypatch.setattr(leadgen_router, "_amocrm_instance", lambda: service.crm.amo)
    assert await lead_qualifier.sync_lead_to_amocrm(
        "Synthetic", PHONE, source="Instagram Direct", ig_user_id="1234",
    ) is None
    assert not service.crm.amo.mock_calls


@pytest.mark.asyncio
async def test_username_match_requires_graph_returned_identity(service):
    service.graph._get_json.return_value = {"ok": True, "id": "1234", "username": "DEMO.test"}
    events.record_meta("1234", "Tel " + SECOND)
    await service.run()
    assert service.crm.numbers() == [SECOND]
    assert await service.writer._known_lead(["direct:ig:1234"]) == 51
    assert not events.pending()


@pytest.mark.asyncio
async def test_messages_without_trusted_origins_and_expired_events_are_ignored(service):
    data = message(PHONE)
    data["message"]["add"][0]["created_at"] = int(time.time()) - 8 * 86400
    events.record_crm(data)
    events.record_crm({"outgoing_message": message(SECOND)["message"]})
    events.record_crm(message(PHONE, author="user"))
    events.record_crm(message(SECOND, origin="telegram"))
    assert not events.pending()


def test_crm_message_log_names_the_channel_without_private_data(service, caplog):
    caplog.set_level("INFO")
    events.record_crm(message(PHONE))
    events.record_crm(message("", origin="instagram_business"))
    events.record_crm(message(SECOND, origin="telegram"))
    events.record_crm(message(PHONE, author="user"))
    odd = message(PHONE, origin="telegram")
    odd["message"]["add"][0]["author"] = "external"
    events.record_crm(odd)  # another channel may send a different shape: skip it, never fail the webhook
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("CRM chat message")]
    assert lines == ["CRM chat message channel=instagram text=True",
                     "CRM chat message channel=instagram text=False",
                     "CRM chat message channel=other text=True"]
    assert PHONE not in caplog.text and SECOND not in caplog.text


@pytest.mark.asyncio
async def test_link_pending_card_only_for_the_same_sender_and_phone(service):
    from src.services.core.leads import ready_leads

    service.crm.rows[0] = example(client={"igsid": "1234"}, last_message_text=PHONE)
    for phone in (PHONE, SECOND):
        await ready_leads.add_ready_lead(service.writer.pool, client_id="1234", name="Synthetic",
                                         phone=phone, details="DM", amo_id=None)
    await service.run()
    rows = await service.writer._sql("SELECT phone, amo_id FROM ready_leads")
    assert {row["phone"]: row["amo_id"] for row in rows} == {PHONE: 51, SECOND: None}


@pytest.mark.parametrize("policy,declined", [
    ({"chat_ids": ["private-chat"]}, ["a"]),
    ({"chat_names": ["Oila  aʼzosi"]}, ["b"]),
    ({"chat_ids": "private-chat"}, []),
    ("broken", []),
    (None, []),
])
@pytest.mark.asyncio
async def test_only_listed_private_chats_are_declined(monkeypatch, tmp_path, policy, declined):
    path = tmp_path / "policy.json"
    if policy is not None:
        path.write_text(policy if isinstance(policy, str) else json.dumps(policy), encoding="utf-8")
    monkeypatch.setenv("CRM_PRIVACY_EXCLUSIONS_PATH", str(path))

    def row(uid, chat, name, service="instagram_business"):
        # Real deliveries carry a timestamp in last_message_text.
        item = example(origin={"chat_id": chat}, client={"name": name}, service=service,
                       last_message_text=1797799366)
        return {**item, "uid": uid}

    crm = CRM()
    crm.rows = [row("a", "private-chat", "X"), row("b", "other", "oila aʼzosi"),
                row("c", "client", "Mijoz"), row("d", "private-chat", "oila aʼzosi", "telegram"),
                row("e", None, None)]
    crm.decline = AsyncMock()
    await intake.decline_private(crm)
    assert [c.args[0] for c in crm.decline.await_args_list] == declined


@pytest.mark.asyncio
async def test_live_timestamp_row_is_promoted_by_webhook_phone(service):
    # Shape of real amoCRM rows: no username, timestamp instead of the message text.
    service.crm.rows[0] = example(client={"name": "Demo", "avatar": "https://example.com/a.jpg"},
                                  service="instagram_business", last_message_text=1797799366)
    await service.run()
    assert service.crm.writes == []
    events.record_crm(message("90 123 45 67", origin="instagram_business"))
    await service.run()
    assert service.crm.writes == ["phone", "accept"] and service.crm.numbers() == [PHONE]


@pytest.mark.parametrize("text", [{"a": 1}, ["x"], True, "yozmang"])
def test_unexpected_or_stopped_text_is_still_rejected(text):
    assert source.parse(example(last_message_text=text)) is None


@pytest.mark.asyncio
async def test_number_in_already_accepted_chat_updates_existing_card(service, monkeypatch):
    from src.services.core.instagram import history_chats

    service.crm.rows.clear()
    service.crm.status = SALES_NEW_STATUS_ID
    talk = {"talk_id": 101, "origin": "instagram", "entity_type": "lead", "entity_id": 51,
            "contact_id": 41, "chat_id": "chat-1", "created_at": int(time.time()) - 120}
    read = AsyncMock(return_value=[talk])
    monkeypatch.setattr(history_chats, "_read", read)
    events.record_crm(message(PHONE))
    await service.run()
    await service.run()
    assert service.crm.writes == ["phone"]
    assert service.crm.numbers() == [PHONE]
    assert events.pending() == []
    assert service.crm.status == SALES_NEW_STATUS_ID


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["wrong_chat", "wrong_contact", "wrong_origin", "two_leads",
                                    "closed", "owned_by_other", "private", "private_chat",
                                    "conflicting_event", "changed"])
async def test_accepted_chat_requires_exact_current_route(service, monkeypatch, reason):
    from src.services.core.instagram import history_chats

    service.crm.rows.clear()
    service.crm.status = SALES_NEW_STATUS_ID
    row = {"talk_id": 101, "origin": "instagram", "entity_type": "lead", "entity_id": 51,
           "contact_id": 41, "chat_id": "chat-1", "created_at": int(time.time()) - 120}
    rows = [row]
    if reason == "wrong_chat":
        row["chat_id"] = "other-chat"
    elif reason == "wrong_contact":
        row["contact_id"] = 42
    elif reason == "wrong_origin":
        row["origin"] = "telegram"
    elif reason == "two_leads":
        rows.append(dict(row, talk_id=102, entity_id=52))
    elif reason == "closed":
        service.crm.status = 142
    elif reason == "owned_by_other":
        intake.exact_contact.return_value = {"id": 999}
    elif reason == "private":
        monkeypatch.setattr(intake, "is_private_contact", lambda **kw: True)
    elif reason == "private_chat":
        monkeypatch.setattr(intake, "is_private_chat", lambda *args: True)
    elif reason == "conflicting_event":
        events.record_crm(message(SECOND, chat="another-chat"))
    read = AsyncMock(return_value=rows)
    if reason == "changed":
        read.side_effect = [rows, [dict(row, entity_id=52)]]
    monkeypatch.setattr(history_chats, "_read", read)
    events.record_crm(message(PHONE))
    await service.run()
    assert not service.crm.writes
    assert events.pending()


@pytest.mark.asyncio
async def test_accepted_chat_appends_phone_without_overwriting_old_value(service, monkeypatch):
    from src.services.core.instagram import history_chats

    service.crm.rows.clear()
    service.crm.status = SALES_NEW_STATUS_ID
    service.crm.contact["custom_fields_values"] = [
        {"field_code": "PHONE", "values": [{"value": SECOND, "enum_code": "WORK"}]}
    ]
    row = {"talk_id": 101, "origin": "instagram", "entity_type": "lead", "entity_id": 51,
           "contact_id": 41, "chat_id": "chat-1", "created_at": int(time.time()) - 120}
    monkeypatch.setattr(history_chats, "_read", AsyncMock(return_value=[row]))
    events.record_crm(message(PHONE))
    await service.run()
    assert service.crm.writes == ["phone"]
    assert service.crm.numbers() == [SECOND, PHONE]
    assert service.crm.contact["custom_fields_values"][0]["values"][0]["enum_code"] == "WORK"


@pytest.mark.asyncio
async def test_manager_or_non_instagram_number_is_never_inserted_to_accepted_chat(service, monkeypatch):
    from src.services.core.instagram import history_chats

    service.crm.rows.clear()
    service.crm.status = SALES_NEW_STATUS_ID
    read = AsyncMock()
    monkeypatch.setattr(history_chats, "_read", read)
    events.record_crm(message(PHONE, author="user"))
    events.record_crm(message(PHONE, origin="telegram"))
    await service.run()
    assert not service.crm.writes
    assert not events.pending()
    read.assert_not_awaited()
