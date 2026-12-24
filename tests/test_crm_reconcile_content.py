"""Synthetic read-only reconciliation scenarios. Never call amoCRM or Telegram."""
import copy
import json

import pytest
import pytest_asyncio

from scripts.crm_mirror_daily_report import format_plain
from src.services.core.crm.parallel import reconcile
from src.services.core.crm.parallel.schema import RemoteLead
from src.services.core.crm.parallel.store import Store
from tests.test_parallel_crm import SQLitePool, lead
from tests.test_parallel_crm_reconcile import FakeRemote, item


@pytest_asyncio.fixture
async def mirror():
    store = Store(SQLitePool())
    await store.init()
    try:
        yield store
    finally:
        store.pool.conn.close()


async def check(store, kind, source):
    remote = FakeRemote({(kind, 1): (source, False)})
    previous = store.pool.conn.total_changes
    report = await reconcile.reconcile(store, remote, kinds=[kind], clock=lambda: 500)
    assert store.pool.conn.total_changes == previous
    return report


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,field,old,new", [
    ("leads", "custom_fields_values", [{"field_id": 1, "values": [{"enum_id": 5}]}],
     [{"field_id": 1, "values": [{"enum_id": 6}]}]),
    ("leads", "_embedded", {"contacts": [{"id": 12}]}, {"contacts": [{"id": 13}]}),
    ("leads", "price", None, 0),
    ("contacts", "custom_fields_values", [{"values": [{"value": "synthetic private"}]}], []),
    ("notes", "params", {"text": "synthetic private"}, {"text": "changed"}),
    ("tasks", "is_completed", False, True),
    ("tasks", "complete_till", 100, 200),
    ("companies", "name", "synthetic private", "changed"),
    ("users", "rights", {"is_active": False}, {"is_active": True}),
    ("pipelines", "_embedded", {"statuses": [{"id": 7}]}, {"statuses": [{"id": 8}]}),
])
async def test_identical_timestamp_different_content_blocks_parity(mirror, kind, field, old, new):
    await mirror.upsert(kind, {**item(11), field: old}, 100)
    report = await check(mirror, kind, [{**item(11), field: new}])
    row = report["kinds"][kind]
    assert row["complete"] and not report["ok"]
    assert row["stale"] == row["same_timestamp"] == 1
    assert row["stale_ids"] == [11]
    assert "synthetic private" not in json.dumps(report)
    for output in (format_plain(report), reconcile.format_uz(report)):
        assert "mazmuni" in output
        assert "bir xil ✅" not in output and "eski holatda" not in output


@pytest.mark.asyncio
async def test_transport_links_and_lead_defaults_do_not_create_false_drift(mirror):
    remote = lead(1, _links={"self": {"href": "synthetic page 1"}},
                  _embedded={"contacts": [{"id": 3, "_links": {"self": {"href": "page 1"}}}]})
    del remote["price"], remote["is_deleted"]
    original = copy.deepcopy(remote)
    stored = RemoteLead.model_validate(remote).model_dump()
    stored["_embedded"]["contacts"][0]["_links"]["self"]["href"] = "page 4"
    stored.pop("_links")
    await mirror.upsert("leads", stored, 100)
    assert (await check(mirror, "leads", [remote]))["ok"]
    assert remote == original
    remote["_embedded"]["contacts"][0]["id"] = 5
    assert not (await check(mirror, "leads", [remote]))["ok"]


@pytest.mark.asyncio
async def test_digest_preserves_list_order_and_non_transport_links(mirror):
    await mirror.upsert("users", {"id": 1, "links": [1, 2], "_links": {"href": "old"}}, 1)
    same = {"links": [1, 2], "_links": {"href": "new"}, "id": 1}
    assert (await check(mirror, "users", [same]))["ok"]
    changed = await check(mirror, "users", [{**same, "links": [2, 1]}])
    row = changed["kinds"]["users"]
    assert row["stale"] == row["untimed_difference"] == 1
    assert not row.get("same_timestamp") and not changed["ok"]
    assert "eski holatda" not in format_plain(changed)


@pytest.mark.asyncio
async def test_mixed_versions_are_not_double_counted_or_sampled_for_totals(mirror):
    rows = [item(i, 101) for i in range(1, 26)]
    await mirror.upsert_many("contacts", [dict(r, name="old") for r in rows], 100)
    await mirror.upsert("contacts", item(26, 99), 100)
    await mirror.upsert("contacts", item(27, 102), 100)
    await mirror.set_meta("cursor_contacts", 100)
    report = await check(mirror, "contacts", [*rows, item(26), item(27, 101)])
    row = report["kinds"]["contacts"]
    assert row["stale"] == 26 and row["same_timestamp"] == 25
    assert row["stale_after_cursor"] == 25
    assert row["stale_ids"] == list(range(1, 21))
    assert row["mirror_newer"] == 1
    assert "1 tasi nusxada eski holatda" in format_plain(report)
    assert "25" in format_plain(report)


@pytest.mark.asyncio
async def test_newer_mirror_needs_recheck_not_an_older_label(mirror):
    await mirror.upsert("tasks", item(1, 102), 100)
    report = await check(mirror, "tasks", [item(1, 101)])
    row = report["kinds"]["tasks"]
    assert not report["ok"] and row["stale"] == 0 and row["mirror_newer"] == 1
    assert "yangiroq" in format_plain(report)
    assert "yangiroq" in reconcile.format_uz(report)


@pytest.mark.asyncio
async def test_repeated_remote_id_never_masks_incomplete_pagination(mirror):
    await mirror.upsert("contacts", item(1), 1)
    pages = {("contacts", 1): ([item(1)], True), ("contacts", 2): ([item(1)], False)}
    report = await reconcile.reconcile(mirror, FakeRemote(pages), kinds=["contacts"])
    assert not report["ok"]
    assert report["kinds"]["contacts"]["complete"] is False
    assert "javob bermadi" not in format_plain(report)


@pytest.mark.asyncio
async def test_bad_mirror_identity_cannot_be_accepted_or_stop_other_collections(mirror):
    await mirror.upsert("tasks", item(1), 100)
    await mirror.sql("UPDATE parallel_crm_entities SET payload=?", [json.dumps(item(2))])
    pages = {("tasks", 1): ([item(1)], False)}
    report = await reconcile.reconcile(mirror, FakeRemote(pages), kinds=["tasks", "leads"])
    assert not report["ok"] and not report["kinds"]["tasks"]["complete"]
    assert report["kinds"]["leads"]["complete"]
    assert "Oisha" in format_plain(report) and "javob bermadi" not in format_plain(report)


@pytest.mark.asyncio
async def test_partial_scan_does_not_claim_deletions_or_publish_examples(mirror):
    await mirror.upsert("contacts", item(17), 100)
    source = FakeRemote({("contacts", 1): ([item(11)], True)})
    report = await reconcile.reconcile(mirror, source, kinds=["contacts"], max_pages=1)
    daily = format_plain(report, "https://synthetic.invalid")
    assert "qisman" in daily and "href" not in daily
    assert "oʻchirilgan" not in daily and "farq bor" not in daily
    assert "ortiqcha" not in reconcile.format_uz(report)


@pytest.mark.asyncio
async def test_reconcile_does_not_change_business_links_or_order_on_input(mirror):
    source = {**item(1), "_embedded": {"tags": [{"id": 4}, {"id": 3}]}}
    await mirror.upsert("leads", {**item(1), "_embedded": {"tags": [{"id": 3}, {"id": 4}]}}, 100)
    report = await check(mirror, "leads", [source])
    assert report["kinds"]["leads"]["same_timestamp"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(("remote_time", "local_time"), [(None, 100), (100, None), (100, True), (-1, 100)])
async def test_missing_timestamp_on_either_side_does_not_prove_which_is_older(mirror, remote_time, local_time):
    await mirror.upsert("tasks", item(1, local_time), 100)
    report = await check(mirror, "tasks", [item(1, remote_time)])
    row = report["kinds"]["tasks"]
    assert not report["ok"] and row["untimed_difference"] == row["stale"] == 1
    assert row["same_timestamp"] == row["mirror_newer"] == 0
    assert "eski holatda" not in format_plain(report)
