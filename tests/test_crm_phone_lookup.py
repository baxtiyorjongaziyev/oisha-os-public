"""Synthetic phone searches with no live traffic or real customer data."""
from unittest.mock import AsyncMock, Mock

import pytest

from src.services.core.crm.amocrm.contacts import AmoCRMContactsMixin
from src.services.core.crm.amocrm.leads_create import AmoCRMLeadsCreateMixin
from src.services.core.crm.parallel import intake
from src.services.core.crm.parallel.store import Store
from src.services.core.leads import hunter
from tests.test_hunter_writer import MemPool

PHONE = "+998000000001"


class SyntheticClient(AmoCRMContactsMixin, AmoCRMLeadsCreateMixin):
    base_url = "https://synthetic.invalid"

    def __init__(self):
        self._load_token = Mock()
        self._get_headers = Mock(return_value={})
        self.add_lead_note = Mock(return_value=True)
        self.add_lead_tag = AsyncMock()
        self.create_contact = Mock(return_value=900)
        self.create_lead_for_contact = Mock(return_value=901)
        self.get_lead = AsyncMock(return_value={"id": 101, "status_id": 20})


def contact(cid, phone=PHONE, leads=(101,)):
    return {"id": cid, "custom_fields_values": [
        {"field_code": "PHONE", "values": [{"value": phone}]}],
        "_embedded": {"leads": [{"id": lid} for lid in leads]}}


def lead(lid=101, cid=10, status=20, pipeline=4):
    return {"id": lid, "status_id": status, "pipeline_id": pipeline,
            "_embedded": {"contacts": [{"id": cid}]}}


def page(kind, rows, more=False):
    result = Mock(status_code=200)
    result.json.return_value = {"_embedded": {kind: rows}, "_links": {"next": {} if not more else {"href": "unused"}}}
    return result


@pytest.fixture
def setup(monkeypatch):
    monkeypatch.setenv("LEAD_ASSIGNMENT_ENABLED", "0")
    monkeypatch.setattr(intake.runtime, "enabled", lambda: False)
    monkeypatch.setattr(hunter, "is_quiet_hours", lambda: False)
    monkeypatch.setattr("requests.post", Mock(side_effect=AssertionError("unexpected POST")))
    get = Mock()
    monkeypatch.setattr("requests.get", get)
    client, db = SyntheticClient(), MemPool()
    return client, get, db, hunter.HunterWriter(client, db)


def candidate():
    return hunter.Candidate(source="meta_lead_ads", name="Synthetic", phone=PHONE,
                            external_id="leadgen:synthetic-test", note="Synthetic note")


def no_write(client):
    client.add_lead_note.assert_not_called()
    client.add_lead_tag.assert_not_awaited()
    client.create_lead_for_contact.assert_not_called()
    client.create_contact.assert_not_called()


@pytest.mark.asyncio
async def test_exact_phone_across_pages_beats_foreign_suffix_and_deduplicates_id(setup):
    client, get, _, writer = setup
    get.side_effect = [
        page("contacts", [contact(11, "+177000000001")], more=True),
        page("contacts", [contact(10)]),
        page("contacts", [contact(10, "000 000 001")]),
        page("leads", [lead()]),
    ]
    result = await writer.submit(candidate())
    assert result.ok and result.state == "duplicate" and result.lead_id == 101
    assert client.add_lead_note.call_args.args[0] == 101
    assert [c.kwargs["params"]["page"] for c in get.call_args_list[:3]] == [1, 2, 1]
    client.create_contact.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("replies,ambiguous", [
    ([page("contacts", [contact(10), contact(11)])], True),
    ([page("contacts", [contact(10)]), page("contacts", [contact(11)])], True),
    ([page("contacts", [contact(10)], more=True), Mock(status_code=503)], False),
    ([page("contacts", [contact(10)]), TimeoutError()], False),
    ([page("contacts", [{"id": 1}])], False),
    ([page("contacts", [contact(True)])], False),
    ([page("contacts", [dict(contact(10), _embedded={})])], False),
    ([Mock(status_code=429)], False),
    ([page("contacts", [contact(10)]), Mock(status_code=204), page("leads", [])], False),
    ([page("contacts", [contact(10)]), Mock(status_code=204), page("leads", [lead(cid=11)])], False),
    ([page("contacts", [contact(10)]), Mock(status_code=204), page("leads", [lead(status=None)])], False),
    ([page("contacts", [contact(10, leads=(101, 102))]), Mock(status_code=204),
      page("leads", [lead(), lead(102)])], True),
])
async def test_incomplete_or_ambiguous_lookup_never_falls_through_to_creation(setup, replies, ambiguous):
    client, get, _, writer = setup
    get.side_effect = replies
    result = await writer.submit(candidate())
    assert not result.ok and result.lead_id is None
    assert (result.state, result.error) == (("review", "ambiguous_phone") if ambiguous else
                                            ("pending", "phone_check_failed"))
    no_write(client)


@pytest.mark.asyncio
async def test_second_search_before_creation_fails_closed_and_releases_reservation(setup):
    client, get, db, writer = setup
    get.side_effect = [Mock(status_code=204), Mock(status_code=204),
                       page("contacts", [contact(10), contact(11)])]
    result = await writer.submit(candidate())
    assert (result.state, result.error) == ("review", "ambiguous_phone")
    assert not db.conn.execute("SELECT 1 FROM hunter_keys WHERE reserved_at IS NOT NULL").fetchall()
    no_write(client)


@pytest.mark.asyncio
async def test_retry_checks_remote_again_and_does_not_choose_first_contact(setup):
    client, get, db, writer = setup
    get.side_effect = [Mock(status_code=503), page("contacts", [contact(10), contact(11)])]
    assert (await writer.submit(candidate())).state == "pending"
    await db.execute("UPDATE hunter_candidates SET changed_at=0")
    assert (await writer.retry_pending())["sent"] == 0
    row = db.conn.execute("SELECT state,error FROM hunter_candidates ORDER BY id DESC LIMIT 1").fetchone()
    assert tuple(row) == ("review", "ambiguous_phone")
    no_write(client)


@pytest.mark.asyncio
async def test_closed_or_other_pipeline_not_chosen_and_only_one_exact_contact_reused(setup):
    client, get, _, _ = setup
    rows = page("contacts", [contact(10, leads=(100, 101))])
    get.side_effect = [rows, Mock(status_code=204), page("leads", [lead(100, status=142), lead()]),
                       rows, Mock(status_code=204)]
    assert await client.ensure_lead("Synthetic", PHONE, reuse_pipeline_id=99) == 901
    assert client.create_lead_for_contact.call_args.kwargs["contact_id"] == 10
    client.create_contact.assert_not_called()


@pytest.mark.asyncio
async def test_automatic_contact_creation_blocks_unverified_new_match(setup, monkeypatch):
    client, get, db, _ = setup
    store = Store(db)
    await store.init()
    monkeypatch.setattr(intake.runtime, "writable", lambda: True)
    monkeypatch.setattr(intake.runtime, "get_store", AsyncMock(return_value=store))
    get.side_effect = [page("contacts", [contact(10), contact(11)])]
    assert await client.create_lead("Synthetic", PHONE) is None
    rows = await store.sql("SELECT state FROM parallel_crm_intake")
    assert rows[0]["state"] == "rejected"
    no_write(client)


@pytest.mark.asyncio
@pytest.mark.parametrize("links", [(), (102,)])
async def test_stale_known_binding_cannot_override_current_lookup(setup, links):
    client, get, _, writer = setup
    await writer.init()
    await writer._bind(hunter.identity_keys(candidate()), 101)
    get.side_effect = [page("contacts", [contact(10, leads=links)]), Mock(status_code=204),
                       page("leads", [lead(102)])]
    result = await writer.submit(candidate())
    assert (result.state, result.error) == ("review", "ambiguous_phone")
    no_write(client)


@pytest.mark.asyncio
async def test_changed_contact_between_preflight_and_creation_is_held(setup):
    client, get, _, _ = setup
    get.side_effect = [Mock(status_code=204), Mock(status_code=204),
                       page("contacts", [contact(10, leads=())]), Mock(status_code=204)]
    assert await client.ensure_lead("Synthetic", PHONE) is None
    no_write(client)


@pytest.mark.asyncio
async def test_verified_sender_with_standalone_deal_can_learn_unclaimed_phone(setup):
    client, get, _, writer = setup
    await writer.init()
    await writer._bind(["ext:tg:7"], 101)
    get.side_effect = [Mock(status_code=204), Mock(status_code=204)]
    event = hunter.Candidate(source="site", name="Synthetic", phone=PHONE, external_id="tg:7")
    result = await writer.submit(event)
    assert result.ok and result.state == "duplicate" and result.lead_id == 101
    assert await writer._known_lead([f"phone:{PHONE}"]) == 101
    client.add_lead_note.assert_called_once()


@pytest.mark.asyncio
async def test_phone_key_alone_cannot_reuse_now_unlinked_deal(setup):
    client, get, _, writer = setup
    await writer.init()
    await writer._bind([f"phone:{PHONE}"], 101)
    get.side_effect = [Mock(status_code=204), Mock(status_code=204)]
    assert (await writer.submit(candidate())).state == "review"
    no_write(client)


@pytest.mark.asyncio
async def test_reopening_between_checks_never_treated_as_new_deal(setup):
    client, get, _, writer = setup
    rows = page("contacts", [contact(10)])
    get.side_effect = [rows, Mock(status_code=204), page("leads", [lead(status=142)]),
                       rows, Mock(status_code=204), page("leads", [lead()])]
    result = await writer.submit(candidate())
    assert (result.state, result.error) == ("pending", "phone_check_failed")
    no_write(client)


@pytest.mark.asyncio
async def test_multi_phone_sender_check_cannot_be_lost_on_a_retry(setup):
    client, get, _, writer = setup
    get.side_effect = [TimeoutError()]
    event = hunter.Candidate(source=hunter.INSTAGRAM, name="Synthetic", phone=PHONE, external_id="ig:7",
                             require_sender_match=True)
    assert (await writer.submit(event)).state == "review"
    no_write(client)
