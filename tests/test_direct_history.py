"""Synthetic history fixtures. A phone, a display name and a lead are not join keys."""
from collections import Counter
from dataclasses import replace
from unittest.mock import AsyncMock, Mock

import pytest

from src.services.core.instagram import direct_history as history
from src.services.core.instagram import direct_sources as source
from src.services.core.instagram.history_archive import Inbox
from src.services.core.leads.hunter import HunterWriter
from tests.test_hunter_writer import MemPool
from tests.test_instagram_direct_intake import CRM, PHONE, SECOND, example


@pytest.fixture
async def service(monkeypatch):
    monkeypatch.setattr(history, "exact_contact", Mock(return_value=None))
    monkeypatch.setattr(history, "is_lead_marked_as_non_client", AsyncMock(return_value=(False, "")))
    crm = CRM()
    graph = Mock(configured=True, instagram_account_id="111")
    graph._get_json.return_value = {"id": "222", "username": "demo.test", "ok": True}
    writer = HunterWriter(crm.amo, MemPool())
    await writer.init()
    yield history.History(crm, writer, graph, Counter())
    writer.pool.conn.close()


def archive(*phones, name=True):
    return {"222": Inbox(names={"demo.test"} if name else set(), numbers=set(phones), messages=1)}


def chats(crm):
    return [source.parse(row) for row in crm.rows]


@pytest.mark.asyncio
async def test_history_audit_then_apply_then_repeat(service):
    crm = service.crm
    await service.process(archive(PHONE), chats(crm))
    assert service.stats["eligible"] == 1 and not crm.writes
    assert not service.writer.pool.conn.execute("SELECT * FROM hunter_keys").fetchall()
    for _ in range(2):
        await service.process(archive(PHONE), chats(crm), apply=True)
    assert crm.writes == ["phone"] and crm.numbers() == [PHONE]
    assert crm.contact["custom_fields_values"][0]["values"][0]["enum_code"] == "WORK"
    assert service.stats["updated"] == service.stats["already"] == 1


@pytest.mark.asyncio
async def test_history_preserves_values_and_status(service):
    crm = service.crm
    crm.status = 142
    crm.contact["custom_fields_values"] = [
        {"field_code": "PHONE", "values": [{"value": SECOND, "enum_id": 5}]}]
    crm.rows = [example(client={"igsid": "222"})]
    await service.process(archive(PHONE, name=False), chats(crm), apply=True)
    assert crm.numbers() == [SECOND, PHONE] and crm.status == 142
    assert crm.contact["custom_fields_values"][0]["values"][0]["enum_id"] == 5


@pytest.mark.asyncio
async def test_current_customer_last_message_only(service):
    crm = service.crm
    crm.rows = [example(last_message_text=PHONE, client={})]
    await service.process({}, chats(crm), apply=True)
    assert crm.writes == ["phone"]


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["other", "two", "stopped", "conflicting", "privacy", "recycled",
                                  "duplicate", "double", "lead_changed", "stale", "chat_link", "note"])
async def test_ambiguous_or_changed_never_writes(service, case, monkeypatch):
    crm = service.crm
    rows = chats(crm)
    pool = archive(PHONE)
    if case == "other":
        history.exact_contact.return_value = {"id": 55}
    if case == "two":
        pool["222"].numbers.add(SECOND)
    if case == "stopped":
        pool["222"].blocked = True
    if case == "conflicting":
        crm.rows = [example(last_message_text=SECOND)]
        rows = chats(crm)
    if case == "privacy":
        monkeypatch.setattr(history, "_safe", lambda *a: False)
    if case == "recycled":
        service.graph._get_json.return_value["username"] = "changed"
    if case == "duplicate":
        rows.append(replace(rows[0], contact=46, lead=57, uid="other"))
    if case == "double":
        pool["333"] = Inbox(numbers={PHONE}, messages=1)
    if case == "lead_changed":
        pool["222"].leads = {700}
    if case == "stale":
        crm.rows = []
    if case == "chat_link":
        await service.writer._bind(["direct:ig:222"], 17)
    if case == "note":
        history.is_lead_marked_as_non_client.return_value = (True, "private")
    await service.process(pool, rows, apply=True)
    assert not crm.writes and not service.stats["updated"]


@pytest.mark.asyncio
async def test_old_binding_requires_original_contact(service):
    crm = service.crm
    await service.writer._bind(["direct:ig:222", "direct:contact:99"], 51)
    await service.process(archive(PHONE), [], apply=True)
    assert not crm.writes


@pytest.mark.asyncio
async def test_bound_history_can_fill_after_chat_left_queue(service):
    await service.writer._bind(["direct:ig:222", "direct:contact:41"], 51)
    await service.process(archive(PHONE), [], apply=True)
    assert service.crm.numbers() == [PHONE] and service.stats["updated"] == 1


@pytest.mark.asyncio
async def test_unknown_sender_not_joined_by_phone_or_name_alone(service):
    service.crm.contact["name"] = "demo.test"
    history.exact_contact.return_value = {"id": 41}
    await service.process(archive(PHONE), [], apply=True)
    assert not service.crm.writes and service.stats["unlinked_present"] == 1


@pytest.mark.asyncio
async def test_unconfirmed_patch_does_not_count(service):
    service.crm.write = AsyncMock(return_value={"id": 41})
    await service.process(archive(PHONE), chats(service.crm), apply=True)
    assert service.stats["unconfirmed"] == 1 and not service.stats["updated"]


@pytest.mark.asyncio
async def test_concurrent_phone_held(service):
    original = service.crm.get
    reads = 0

    async def change(path, params=None):
        nonlocal reads
        result = await original(path, params)
        if path.endswith("contacts/41"):
            reads += 1
            if reads > 1:
                result["custom_fields_values"] = [{"field_code": "PHONE", "values": [{"value": SECOND}]}]
        return result

    service.crm.get = change
    await service.process(archive(PHONE), chats(service.crm), apply=True)
    assert not service.crm.writes


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["stopped", "ext_only", "lost_id", "outbound", "held_elsewhere"])
async def test_cannot_restore_unsafe_chat_from_stale_evidence(service, case):
    crm = service.crm
    pool = archive(PHONE)
    await service.writer._bind(["ext:ig:222" if case == "ext_only" else "direct:ig:222",
                                "direct:contact:41"], 51)
    rows = []
    if case == "stopped":
        service.excluded = {("contacts", 41)}
    if case in ("lost_id", "outbound", "held_elsewhere"):
        rows = [source.parse(example(client={"igsid": "222"}))]
        crm.rows = [example(client={"igsid": "222"})]
    if case == "lost_id":
        crm.rows = [example(client={})]
    if case == "outbound":
        rows = [source.parse(example(client={"igsid": "222"}, last_message_text=PHONE))]
        crm.rows = [example(client={"igsid": "222"}, last_message_text=PHONE, direction="out")]
    if case == "held_elsewhere":
        pool["333"] = Inbox(blocked=True, held_numbers={PHONE})
    await service.process(pool, rows, apply=True)
    assert not crm.writes


@pytest.mark.asyncio
@pytest.mark.parametrize("reassigned", [False, True])
async def test_talk_only_live_chat_link(service, reassigned):
    from tests.test_history_chats import page, talk

    crm = service.crm
    crm.contact["custom_fields_values"] = [{"field_name": "Instagram", "values": [{"value": "demo.test"}]}]
    crm._get = Mock()
    row = talk(contact_id=41, entity_id=11 if reassigned else 51)
    crm._send = AsyncMock(return_value=page("talks", [row]))
    item = source.Chat("", 51, 41, 1234, "chat1", "", "demo.test", "")
    await service.process(archive(PHONE), [item], apply=True)
    assert crm.writes == ([] if reassigned else ["phone"])


@pytest.mark.asyncio
async def test_audit_orchestration_runs_in_read_only_mode(service, monkeypatch):
    from src.services.core.instagram import history_archive, history_chats

    monkeypatch.setattr(history_archive, "collect", Mock(return_value=archive(PHONE)))
    monkeypatch.setattr(history_archive, "gather_logs", AsyncMock())
    monkeypatch.setattr(history_chats, "collect", AsyncMock(return_value=chats(service.crm)))
    await service.run()
    assert service.stats["eligible"] == 1 and not service.crm.writes
