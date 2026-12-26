"""Manual intake tests use isolated SQLite, synthetic IDs and stubbed CRM transport."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from src.api.rbac import Principal, Role
from src.api.crm import lead_create as crm_lead_create
from src.services.core.crm.amocrm.contacts import AmoCRMContactsMixin
from src.services.core.crm.amocrm.leads_create import AmoCRMLeadsCreateMixin
from src.services.core.crm.parallel import intake
from tests.test_parallel_crm import lead, seller, store as store
from tests.test_parallel_crm_write_scope import HEADERS, ROOT, case as case

FORM = {"name": "Synthetic", "phone": "+998000000001", "confirm_separate": True}
PATH = ROOT + "/leads"


class Writer(AmoCRMLeadsCreateMixin, AmoCRMContactsMixin):
    base_url = "https://synthetic.invalid"


def reply(kind, key):
    return {"_embedded": {kind: [{"id": key}]}}


@pytest.fixture
def panel(case, monkeypatch):
    writer = Writer()
    writer._load_token = Mock()
    writer._get_headers = Mock(return_value={})
    writer.refresh_token = Mock(return_value=True)
    writer.add_lead_note = Mock(return_value=reply("notes", 97))
    row = lead(4321, pipeline_id=crm_lead_create.SALES_PIPELINE_ID, status_id=crm_lead_create.SALES_NEW_STATUS_ID,
               custom_fields_values=seller(5), _embedded={"contacts": [{"id": 88}]})
    writer.get_lead = AsyncMock(return_value=row)
    writer.get_contact_by_phone = Mock(side_effect=AssertionError("No synthetic contact lookup expected"))
    case.bodies = {"leads": reply("leads", 4321), "contacts": reply("contacts", 88)}
    case.posts = []

    def post(url, **kwargs):
        case.posts.append((url, kwargs))
        kind = url.split("/")[-1]
        return SimpleNamespace(status_code=201, json=lambda: case.bodies[kind])

    case.writer, case.read = writer, AsyncMock(return_value=row)
    monkeypatch.setattr("requests.post", post)
    monkeypatch.setattr(crm_lead_create, "_amocrm", lambda: writer)
    monkeypatch.setattr(intake, "AmoRemote", lambda client: SimpleNamespace(lead=case.read))
    return case


def send(panel):
    return panel.client.post(PATH, json=FORM, headers=HEADERS)


def record(panel):
    rows = asyncio.run(panel.store.sql("SELECT state,remote_id,payload FROM parallel_crm_intake"))
    assert len(rows) == 1
    return rows[0]


def test_confirm_only_new_contact_and_exact_deal_once(panel):
    response = send(panel)
    assert response.status_code == 201
    assert response.json() == {"ok": True, "lead_id": 4321, "note_saved": True}
    assert record(panel) == {"state": "verified", "remote_id": 4321, "payload": "{}"}
    assert asyncio.run(panel.store.get("leads", 4321)) == panel.read.return_value
    retry = send(panel)
    assert retry.status_code == 409 and "4321" not in retry.text
    assert len(panel.posts) == 2
    assert all(options["allow_redirects"] is False for _, options in panel.posts)
    panel.writer.add_lead_note.assert_called_once()


@pytest.mark.parametrize("role", [Role.OWNER, Role.SELLER])
@pytest.mark.parametrize("failure", [
    "timeout", "wrong_id", "deleted", "pipeline", "no_contacts", "different_contact",
    "string_contact", "boolean_contact", "multiple_contacts", "write_failed", "older_response",
])
def test_failed_readback_never_exposes_an_id_or_publishes_a_note(panel, role, failure, monkeypatch):
    panel.who[0] = Principal("71", role, "session")
    row = panel.read.return_value
    if failure == "timeout":
        panel.read.side_effect = TimeoutError("PRIVATE")
    elif failure == "write_failed":
        sql = panel.store.sql

        async def fail(query, args=None):
            if "INSERT INTO parallel_crm_entities" in query:
                raise RuntimeError("PRIVATE")
            return await sql(query, args)

        monkeypatch.setattr(panel.store, "sql", fail)
    elif failure == "older_response":
        newer = dict(row, updated_at=row["updated_at"]+10, _embedded={"contacts": [{"id": 87}]})
        asyncio.run(panel.store.upsert("leads", newer, 100))
    else:
        row.update({
            "wrong_id": {"id": 4322}, "deleted": {"is_deleted": True}, "pipeline": {"pipeline_id": 901},
            "no_contacts": {"_embedded": {}}, "different_contact": {"_embedded": {"contacts": [{"id": 87}]}},
            "string_contact": {"_embedded": {"contacts": [{"id": "88"}]}},
            "boolean_contact": {"_embedded": {"contacts": [{"id": True}]}},
            "multiple_contacts": {"_embedded": {"contacts": [{"id": 88}, {"id": 89}]}},
        }[failure])
    result = send(panel)
    assert result.status_code == 409
    assert "4321" not in result.text and "lead_id" not in result.text and "PRIVATE" not in result.text
    seen = record(panel)
    assert (seen["state"], seen["remote_id"]) == ("uncertain", 4321)
    if failure == "older_response":
        assert asyncio.run(panel.store.get("leads", 4321)) == newer
    assert send(panel).status_code == 409
    assert len(panel.posts) == 2
    panel.writer.add_lead_note.assert_not_called()


def test_seller_transfer_before_mirror_commit_cannot_confirm(panel):
    panel.read.return_value["custom_fields_values"] = seller(6)
    assert send(panel).status_code == 409
    assert record(panel)["state"] == "uncertain"
    panel.writer.add_lead_note.assert_not_called()


@pytest.mark.parametrize("kind", ["contacts", "leads"])
@pytest.mark.parametrize("problem", ["extra", "nested_error", "flat", "invalid"])
def test_bad_create_receipts_stop_before_next_write(panel, kind, problem):
    result = panel.bodies[kind]
    items = result["_embedded"][kind]
    if problem == "extra":
        items.append({"id": 999})
    elif problem == "nested_error":
        items[0]["errors"] = [{"message": "PRIVATE"}]
    elif problem == "flat":
        panel.bodies[kind] = items[0]
    else:
        items[0]["id"] = True
    for _ in range(2):
        response = send(panel)
        assert response.status_code in (409, 502) and "lead_id" not in response.text
    assert len(panel.posts) == (1 if kind == "contacts" else 2)
    assert record(panel)["state"] == "uncertain"
    panel.writer.add_lead_note.assert_not_called()
    panel.read.assert_not_awaited()


def test_automated_caller_cannot_reuse_an_uncertain_manual_id(panel):
    panel.read.side_effect = TimeoutError("PRIVATE")
    send(panel)
    auto = asyncio.run(panel.writer.create_lead(
        name=FORM["name"], phone=FORM["phone"], pipeline_id=crm_lead_create.SALES_PIPELINE_ID,
        status_id=crm_lead_create.SALES_NEW_STATUS_ID, custom_fields=crm_lead_create.seller_field_payload(5)))
    assert auto is None
    assert len(panel.posts) == 2


def test_without_mirror_manual_creation_still_needs_readback(panel, monkeypatch):
    monkeypatch.setattr(intake.runtime, "writable", lambda: False)
    panel.read.side_effect = TimeoutError("PRIVATE")
    with pytest.raises(intake.ManualIntakeUnverified):
        asyncio.run(panel.writer.create_lead(name=FORM["name"], phone=FORM["phone"], separate_contact=True))
    assert not asyncio.run(panel.store.sql("SELECT state FROM parallel_crm_intake"))


@pytest.mark.parametrize("result", [False, True, {}, {"errors": ["PRIVATE"]}, TimeoutError("PRIVATE")])
def test_note_failure_after_verification_never_asks_for_a_second_lead(panel, result):
    if isinstance(result, Exception):
        panel.writer.add_lead_note.side_effect = result
    else:
        panel.writer.add_lead_note.return_value = result
    response = send(panel)
    assert response.status_code == 201
    assert response.json() == {"ok": True, "lead_id": 4321, "note_saved": False}
    assert record(panel)["state"] == "verified"
    assert send(panel).status_code == 409
    panel.writer.add_lead_note.assert_called_once()


def test_negative_active_lookup_does_not_reuse_old_receipt_for_a_note(panel):
    assert send(panel).status_code == 201
    panel.writer.find_active_lead_by_phone = Mock(return_value=None)
    result = asyncio.run(panel.writer.ensure_lead(
        name=FORM["name"], phone=FORM["phone"], note="PRIVATE SECOND NOTE",
        pipeline_id=crm_lead_create.SALES_PIPELINE_ID, reuse_pipeline_id=crm_lead_create.SALES_PIPELINE_ID,
        status_id=crm_lead_create.SALES_NEW_STATUS_ID, custom_fields=crm_lead_create.seller_field_payload(5)))
    assert result is None
    assert len(panel.posts) == 2
    panel.writer.add_lead_note.assert_called_once()


def test_auth_refresh_never_follows_mutation_redirects(panel, monkeypatch):
    from src.services.core.crm.amocrm.tasks_notes import AmoCRMTasksNotesMixin

    class WithNotes(Writer, AmoCRMTasksNotesMixin):
        pass

    writer = WithNotes()
    writer._load_token = Mock()
    writer._get_headers = Mock(return_value={})
    writer.get_lead = panel.writer.get_lead
    writer.refresh_token = Mock(return_value=True)
    monkeypatch.setattr(crm_lead_create, "_amocrm", lambda: writer)
    responses = [SimpleNamespace(status_code=201, json=lambda: reply("contacts", 88)),
                 SimpleNamespace(status_code=401), SimpleNamespace(status_code=201, json=lambda: reply("leads", 4321)),
                 SimpleNamespace(status_code=401), SimpleNamespace(status_code=307, text="Synthetic redirect")]
    post = Mock(side_effect=responses)
    monkeypatch.setattr("requests.post", post)
    result = send(panel)
    assert result.status_code == 201 and result.json()["note_saved"] is False
    assert post.call_count == 5 and all(c.kwargs["allow_redirects"] is False for c in post.call_args_list)


def test_lost_local_finalization_returns_a_safe_failure(panel, monkeypatch):
    original = panel.store.sql

    async def reject_receipt(query, args=None):
        if "UPDATE parallel_crm_intake" in query:
            raise RuntimeError("PRIVATE")
        return await original(query, args)

    monkeypatch.setattr(panel.store, "sql", reject_receipt)
    response = send(panel)
    assert response.status_code == 409 and "PRIVATE" not in response.text
    assert "lead_id" not in response.json()
    assert record(panel)["state"] == "sending"
    assert send(panel).status_code == 409 and len(panel.posts) == 2
    panel.writer.add_lead_note.assert_not_called()


def test_transfer_between_mirror_insert_and_commit_does_not_release_id(panel, monkeypatch):
    original = panel.store.sql

    async def change(query, args=None):
        if "UPDATE parallel_crm_intake SET state='verified'" in query:
            other = dict(panel.read.return_value, custom_fields_values=seller(6))
            await panel.store.upsert("leads", other, 102)
        return await original(query, args)

    monkeypatch.setattr(panel.store, "sql", change)
    assert send(panel).status_code == 409
    assert record(panel)["state"] == "uncertain"
    assert len(panel.posts) == 2
    panel.writer.add_lead_note.assert_not_called()
