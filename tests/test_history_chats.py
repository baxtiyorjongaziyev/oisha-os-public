"""Synthetic CRM pages, no live access."""
from collections import Counter

import pytest

from src.services.core.amocrm_mcp.client import AmoReadError, NoContent, path_allowed
from src.services.core.crm.amocrm_pipeline_config import SALES_PIPELINE_ID
from src.services.core.instagram import history_chats
from src.services.core.instagram.direct_sources import Chat

UNSORTED = "/api/v4/leads/unsorted"
TALKS = "/api/v4/talks"
CONTACTS = "/api/v4/contacts"


def unsorted(index=1, **changes):
    return {
        "category": "chats", "pipeline_id": SALES_PIPELINE_ID,
        "uid": f"u{index}", "created_at": 1234,
        "_embedded": {"leads": [{"id": index + 10}], "contacts": [{"id": index}]},
        "metadata": {"service": "instagram", "origin": {"chat_id": f"chat{index}"},
                     "client": {"username": f"user.{index}", "igsid": str(index + 50)},
                     "last_message_text": "Tel +998 90 123 45 67"},
        **changes,
    }


def talk(index=1, **changes):
    return {
        "talk_id": 1000 + index, "origin": "instagram", "created_at": 1234,
        "chat_id": f"chat{index}", "contact_id": index, "entity_type": "lead",
        "entity_id": index + 10, "status": "closed", "last_message_text": "901234567",
        "name": "@misleading", **changes,
    }


def page(kind, rows, index=1, more=False):
    return {"_embedded": {kind: rows}, "_page": index,
            "_links": {"next": {"href": "https://example.invalid"}} if more else {}}


def contact(index):
    return {"id": index, "custom_fields_values": [{"field_code": "IM", "values": [
        {"enum": "INSTAGRAM", "value": f"@TEST_{index}"}]}]}


class FakeCRM:
    _get = object()

    def __init__(self, unsorted_rows=(), talk_rows=()):
        self.pages = {UNSORTED: [page("unsorted", list(unsorted_rows))],
                      TALKS: [page("talks", list(talk_rows))]}
        self.calls = []

    async def _send(self, fn, path, *, params, idempotent):
        assert fn is self._get and path == TALKS and idempotent
        assert "filter[only_in_work]" not in params
        return self._response(path, params)

    async def get(self, path, params):
        assert path in (UNSORTED, CONTACTS)
        if path == UNSORTED:
            assert params["filter[category][]"] == "chats"
            assert params["filter[pipeline_id]"] == SALES_PIPELINE_ID
        return self._response(path, params)

    def _response(self, path, params):
        self.calls.append((path, params))
        if path == CONTACTS and path not in self.pages:
            return page("contacts", [contact(i) for i in params["filter[id][]"]])
        value = self.pages[path][params["page"] - 1]
        if isinstance(value, Exception):
            raise value
        return value


async def test_combines_the_same_card_preserving_metadata_and_only_incoming_text():
    crm = FakeCRM([unsorted()], [talk(), talk(2), talk(2, talk_id=999)])
    counts = Counter()
    rows = await history_chats.collect(crm, counts)
    assert not path_allowed(TALKS)
    assert rows == [
        Chat("u1", 11, 1, 1234, "chat1", "51", "user.1", "Tel +998 90 123 45 67"),
        Chat("", 12, 2, 1234, "chat2", "", "test_2", ""),
    ]
    assert counts["unsorted_chats"] == 1 and counts["ig_talks"] == 3
    assert counts["unsorted_scanned"] == 1 and counts["talks_scanned"] == 3
    assert counts["crm_with_handle"] == 2 and counts["crm_with_igsid"] == 1
    assert [p["filter[id][]"] for route, p in crm.calls if route == CONTACTS] == [[2]]
    for key in ("unsorted_error", "talks_error", "contact_error"):
        assert key in counts and counts[key] == 0


async def test_unbounded_paging_and_batched_structured_lookup():
    crm = FakeCRM()
    crm.pages[UNSORTED] = [page("unsorted", [unsorted(i)], i, i < 8) for i in range(1, 9)]
    crm.pages[TALKS] = [page("talks", [talk(i)], i - 8, i < 15) for i in range(9, 16)]
    counts = Counter()
    rows = await history_chats.collect(crm, counts)
    assert [r.contact for r in rows] == list(range(1, 16))
    assert counts["ig_talks"] == 7 and counts["unsorted_chats"] == 8
    assert [p["filter[id][]"] for route, p in crm.calls if route == CONTACTS] == [list(range(9, 16))]


async def test_identity_provenance_and_embedded_references():
    crm = FakeCRM(
        [unsorted(pipeline_id=9), unsorted(2, category="forms")],
        [talk(3, origin="telegram"), talk(4, origin="not instagram"), talk(5, entity_type="customer"),
         talk(6, contact_id=True), talk(7, origin="instagram facebook"),
         talk(8, _embedded={"contacts": [{"id": 12}]}), talk(9, contact_id=None, entity_id=None,
              _embedded={"contacts": [{"id": 9}], "leads": [{"id": 19}]}),
         talk(10, origin="Instagram Direct")],
    )
    crm.pages[CONTACTS] = [page("contacts", [
        {"id": 9, "name": "@not_a_handle", "custom_fields_values": None},
        {"id": 10, "custom_fields_values": [{"field_code": "WEB", "values": [
            {"value": "https://instagram.com/OFFICIAL/"}]}]},
    ])]
    rows = await history_chats.collect(crm, Counter())
    assert [(r.contact, r.username) for r in rows] == [(9, ""), (10, "official")]


async def test_no_contact_lookup_can_replace_explicit_identity():
    row = unsorted()
    del row["metadata"]["client"]["username"]
    row["metadata"]["client"]["name"] = "@unrelated"
    row["metadata"]["to"] = "123"
    rows = await history_chats.collect(FakeCRM([row]), Counter())
    assert rows[0].sender == "51"
    assert not rows[0].username


async def test_conflicting_identifiers_and_outbound_evidence_do_not_escape():
    bad = unsorted(2)
    bad["metadata"]["igsid"] = "999"
    outgoing = unsorted(3)
    outgoing["metadata"]["last_message_direction"] = "outgoing"
    crm = FakeCRM([unsorted(), bad, outgoing], [talk(4, chat_id="chat1"), talk(5), talk(6, contact_id=5)])
    rows = await history_chats.collect(crm, Counter())
    assert all(r.contact == 3 and not r.text for r in rows)


@pytest.mark.parametrize("broken", [
    {}, {"_embedded": {"talks": None}}, page("talks", [talk()], 5),
    page("talks", [], more=True), AmoReadError("unavailable"),
])
async def test_bad_talks_preserve_independent_unsorted(broken):
    crm = FakeCRM([unsorted()])
    crm.pages[TALKS] = [broken]
    counts = Counter()
    rows = await history_chats.collect(crm, counts)
    assert [row.uid for row in rows] == ["u1"]
    assert counts["talks_error"] == 1 and not counts["unsorted_error"]


async def test_repeat_page_cannot_claim_full_scan_and_contact_failure_keeps_keys():
    crm = FakeCRM(talk_rows=[talk(2)])
    crm.pages[UNSORTED] = [page("unsorted", [unsorted()], i, True) for i in [1, 2]]
    crm.pages[CONTACTS] = [AmoReadError("unavailable")]
    counts = Counter()
    rows = await history_chats.collect(crm, counts)
    assert rows == [Chat("", 12, 2, 1234, "chat2", "", "", "")]
    assert counts["unsorted_error"] == 1 and counts["contact_error"] == 1
    assert len(crm.calls) == 4


async def test_absent_accessible_contacts_and_empty_pages():
    crm = FakeCRM(talk_rows=[talk(2)])
    crm.pages[UNSORTED] = [NoContent()]
    crm.pages[CONTACTS] = [NoContent()]
    counts = Counter()
    rows = await history_chats.collect(crm, counts)
    assert rows[0].username == "" and rows[0].contact == 2
    assert not counts["unsorted_error"] and not counts["talks_error"]


async def test_talks_cannot_bypass_stopped_or_conflicting_unsorted_identity():
    stopped = unsorted(1)
    stopped["metadata"]["last_message_text"] = "Telefon qilmang"
    conflicting = unsorted(2)
    conflicting["metadata"]["igsid"] = "100"
    crm = FakeCRM([stopped, conflicting], [talk(1), talk(2), talk(3)])
    rows = await history_chats.collect(crm, Counter())
    assert [r.contact for r in rows] == [3]


async def test_new_handle_cannot_reclaim_conflicting_alias():
    crm = FakeCRM([unsorted(1), unsorted(2)], [talk(1, chat_id="old"), talk(3), talk(4)])
    crm.pages[CONTACTS] = [page("contacts", [
        {"id": 3, "custom_fields_values": [{"field_code": "INSTAGRAM", "values": [{"value": "user.1"}]}]},
        contact(4),
    ])]
    rows = await history_chats.collect(crm, Counter())
    assert [r.contact for r in rows] == [2, 4]


async def test_batches_contacts_across_large_pages():
    crm = FakeCRM(talk_rows=[talk(i) for i in range(1, 232)])
    rows = await history_chats.collect(crm, Counter())
    assert len(rows) == 231 and all(r.username == f"test_{r.contact}" for r in rows)
    assert [len(p["filter[id][]"]) for route, p in crm.calls if route == CONTACTS] == [100, 100, 31]


@pytest.mark.parametrize("response", [
    [contact(1), contact(42)], [contact(1), contact(1)], [{"id": 1, "custom_fields_values": "bad"}],
])
async def test_rejects_mismatched_or_malformed_batch(response):
    crm = FakeCRM(talk_rows=[talk(1)])
    crm.pages[CONTACTS] = [page("contacts", response)]
    counts = Counter()
    rows = await history_chats.collect(crm, counts)
    assert not rows[0].username and counts["contact_error"] == 1


def field(name="Instagram", value="@local.brand", **extra):
    return {"field_name": name, "values": [{"value": value}], **extra}


@pytest.mark.parametrize("name", ["Instagram", "Инстаграм"])
@pytest.mark.parametrize("value", ["@local.brand", "LOCAL.brand", "https://www.instagram.com/local.brand/"])
async def test_exact_dedicated_custom_fields(name, value):
    record = {"id": 1, "custom_fields_values": [field(name, value, field_code=None, field_type="text")]}
    assert history_chats.contact_handle(record) == "local.brand"
    crm = FakeCRM(talk_rows=[talk()])
    crm.pages[CONTACTS] = [page("contacts", [record])]
    rows = await history_chats.collect(crm, Counter())
    assert rows[0].username == "local.brand"


@pytest.mark.parametrize("descriptor", [
    field("Instagram account"), field("instagram"), field("Instagram "), field("Инстаграм менеджера"),
    field(field_code="PHONE"), field(field_type="numeric"), field(value="https://example.test/local.brand"),
    field(value="not a handle"), field(value="998901234567"), field(value="https://instagram.com/direct/"),
    field(value="https://instagram.com/p/example"), field(value="First Last"),
])
def test_no_guessing_from_unstructured_or_nonhandle_fields(descriptor):
    assert not history_chats.contact_handle({"name": "@other", "custom_fields_values": [descriptor]})


async def test_structured_handle_disagreement_is_excluded_even_from_fallback():
    record = contact(1)
    record["custom_fields_values"].append(field())
    assert not history_chats.contact_handle(record)
    with pytest.raises(ValueError):
        history_chats.contact_handle(record, strict=True)
    crm = FakeCRM(talk_rows=[talk()])
    crm.pages[CONTACTS] = [page("contacts", [record])]
    excluded = set()
    assert not await history_chats.collect(crm, Counter(), excluded)
    assert excluded == {("contacts", 1), ("leads", 11)}


async def test_all_rejected_crm_references_propagate_to_fallback_with_counts():
    blocked = unsorted(1)
    blocked["metadata"]["last_message_text"] = "Telefon qilmang"
    no_ig = unsorted(2, metadata={"service": "telegram"})
    multi = unsorted(3, _embedded={"leads": [{"id": 13}], "contacts": [{"id": 3}, {"id": 30}]})
    crm = FakeCRM([blocked, no_ig, multi, unsorted(4)], [
        talk(5, _embedded={"contacts": [{"id": 50}], "leads": [{"id": 55}]}),
        talk(6, chat_id="chat7"), talk(7), talk(8, origin="telegram"), talk(9),
    ])
    excluded = {("contacts", 99)}
    counts = Counter()
    rows = await history_chats.collect(crm, counts, excluded=excluded)
    assert [row.contact for row in rows] == [4, 9]
    assert counts["unsorted_ig_origin"] == 3 and counts["talks_ig_origin"] == 4
    assert counts["unsorted_chats"] == 1 and counts["ig_talks"] == 3
    assert excluded == ({("leads", i) for i in (11, 13, 15, 55, 16, 17)}
                        | {("contacts", i) for i in (99, 1, 3, 30, 5, 50, 6, 7)})


async def test_empty_and_failed_sources_keep_all_counters_numeric():
    counts = Counter()
    crm = FakeCRM()
    crm.pages[TALKS] = [AmoReadError("unavailable")]
    assert await history_chats.collect(crm, counts, set()) == []
    assert {"talks_ig_origin", "unsorted_ig_origin"} <= set(counts)
    assert all(type(n) is int and n >= 0 for n in counts.values())


async def test_talks_live_boundary_overlap_and_last_204_are_safe():
    crm = FakeCRM()
    crm.pages[TALKS] = [
        page("talks", [talk(1), talk(2), talk(3)], 1, True),
        page("talks", [talk(2), talk(3), talk(4, origin="telegram")], 2, True),
        NoContent(),
    ]
    counts = Counter()
    rows = await history_chats.collect(crm, counts)
    assert [r.contact for r in rows] == [1, 2, 3]
    assert counts["talks_raw"] == 6 and counts["talks_ig_raw"] == 5
    assert counts["talks_scanned"] == 4 and counts["talks_ig_origin"] == 3
    assert counts["talks_pages"] == 3 and counts["talks_overlap"] == 2
    assert counts["talks_end_204"] == 1 and counts["talks_error"] == 0


@pytest.mark.parametrize("next_page,reason", [
    ([talk(2), talk(1)], "repeat"),
    ([talk(1), talk(3)], "repeat"),
    ([talk(1), talk(2)], "repeat"),
    ([talk(2, contact_id=99), talk(3)], "conflict"),
    ([talk(3), talk(3)], "repeat"),
    ([talk(3, talk_id=True), talk(4)], "key"),
])
async def test_talks_reject_unsafe_overlap_and_preserve_raw_diagnostics(next_page, reason):
    crm = FakeCRM()
    crm.pages[TALKS] = [page("talks", [talk(1), talk(2)], 1, True), page("talks", next_page, 2)]
    counts = Counter()
    rows = await history_chats.collect(crm, counts)
    assert not rows
    assert counts["talks_raw"] == counts["talks_ig_raw"] == 4
    assert not counts["talks_scanned"] and counts["talks_error"] == 1
    assert counts["talks_fail_" + reason] == 1


@pytest.mark.parametrize("succeed", [True, False])
async def test_transient_read_retries_only_failed_page(succeed, monkeypatch):
    crm = FakeCRM()
    crm.pages[TALKS] = [page("talks", [talk()], 1, True), page("talks", [talk(2)], 2)]
    original, pages = crm._send, []

    async def flaky(fn, route, **opts):
        pages.append(opts["params"]["page"])
        if pages[-1] == 2 and (not succeed or len(pages) == 2):
            raise AmoReadError("unavailable")
        return await original(fn, route, **opts)

    async def no_wait(_):
        pass

    monkeypatch.setattr("asyncio.sleep", no_wait)
    crm._send = flaky
    counts = Counter()
    rows = await history_chats.collect(crm, counts)
    assert pages == ([1, 2, 2] if succeed else [1, 2, 2, 2])
    assert counts["talks_retries"] == len(pages) - 2
    assert counts["talks_raw"] == (2 if succeed else 1)
    assert len(rows) == (2 if succeed else 0)
    assert counts["talks_fail_read"] == counts["talks_error"] == int(not succeed)


async def test_talks_bad_page_is_diagnosed_without_trusting_its_rows():
    crm = FakeCRM()
    crm.pages[TALKS] = [page("talks", [talk()], 4)]
    counts = Counter()
    assert not await history_chats.collect(crm, counts)
    assert counts["talks_raw"] == counts["talks_ig_raw"] == 1
    assert counts["talks_fail_page"] == 1 and not counts["talks_scanned"]


async def test_no_retry_of_permanent_access_denial():
    crm = FakeCRM()
    crm.pages[TALKS] = [AmoReadError("amoCRM HTTP 403")]
    counts = Counter()
    assert not await history_chats.collect(crm, counts)
    assert counts["talks_fail_read"] == 1 and counts["talks_retries"] == 0


async def test_talks_parse_failure_counted_without_exposing_payload():
    crm = FakeCRM(talk_rows=[talk(1, _embedded="bad")])
    counts = Counter()
    assert not await history_chats.collect(crm, counts)
    assert counts["talks_fail_parse"] == counts["talks_error"] == counts["talks_ig_raw"] == 1
    assert all(type(n) is int for n in counts.values())


async def test_history_services_and_canonical_reference_strings():
    row = unsorted()
    row["metadata"]["service"] = "facebook.instagram"
    row["_embedded"]["contacts"][0]["id"] = "1"
    row["_embedded"]["leads"][0]["id"] = "11"
    crm = FakeCRM([row], [
        talk(2, entity_id="12", contact_id="2", talk_id="1002", origin="facebook.instagram"),
        talk(3, entity_id="013", contact_id="3"), talk(4, origin="facebook"),
    ])
    counts, excluded = Counter(), set()
    rows = await history_chats.collect(crm, counts, excluded)
    assert [(r.lead, r.contact) for r in rows] == [(11, 1), (12, 2)]
    assert counts["talks_ig_raw"] == 2 and ("contacts", 3) in excluded
    assert not counts["talks_error"]
    await history_chats._read(crm, TALKS, {"filter[contact_id]": 2})
    assert crm.calls[-1][1]["filter[contact_id]"] == 2


def test_talks_total_items_pages_without_links():
    rows = [{"talk_id": i} for i in range(250)]
    assert history_chats._page({"_embedded": {"talks": rows}, "_total_items": 260}, "talks", 1) == (rows, True)
    tail = rows[:10]
    assert history_chats._page({"_embedded": {"talks": tail}, "_total_items": 260}, "talks", 2) == (tail, False)
    assert history_chats._page({"_embedded": {"talks": []}, "_total_items": 0}, "talks", 1) == ([], False)
    for bad in ({"_embedded": {"talks": rows[:249]}, "_total_items": 260},
                {"_embedded": {"talks": rows}, "_total_items": 250, "_page": 2}):
        with pytest.raises(ValueError):
            history_chats._page(bad, "talks", 1)
