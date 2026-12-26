"""Custom field edits: synthetic deal, isolated outbox, no live amoCRM calls."""
import asyncio
import copy
import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from src.api.rbac import Principal, Role
from src.services.core.crm.parallel import custom_fields as custom
from src.services.core.crm.parallel.fields import lead_fields
from src.services.core.crm.parallel.remote import AmoRemote
from src.services.core.crm.parallel.schema import LeadPatch, revision
from src.services.core.crm.parallel.sync import Sync
from src.services.core.crm.seller_field import SELLER_FIELD_ID
from tests.test_parallel_crm import FakeRemote, lead, seller, store as store
from tests.test_parallel_crm_console import BOOT, SETUP
from tests.test_parallel_crm_write_scope import HEADERS, ROOT, case as case, dispatch

SOURCE, SERVICE, BRAND, NEED = "1034663", "1552241", "1551701", "1552243"
DAY, ADVANCE, OWNER = "1552247", "1545969", str(SELLER_FIELD_ID)
MIDNIGHT = 1797274800  # 15.12.2026 00:00 Tashkent

DEFS = [{"id": int(key), "name": name, "type": custom.EDITABLE[int(key)],
         "options": [{"id": i, "name": f"Option {i}"} for i in options]}
        for key, name, options in [
            (SOURCE, "Source", (1, 2)), (SERVICE, "Service", (11, 12, 13)), (BRAND, "Brand", ()),
            (NEED, "Need", ()), (DAY, "Day", ()), (ADVANCE, "Advance", ()), (OWNER, "Sotuvchi", (5, 6))]]
FILLED = [
    {"field_id": int(SOURCE), "field_name": "Source", "field_type": "select",
     "values": [{"value": "Option 1", "enum_id": 1}]},
    {"field_id": int(SERVICE), "field_name": "Service", "field_type": "multiselect",
     "values": [{"value": "Option 12", "enum_id": 12}, {"value": "Old", "enum_id": 99}]},
    {"field_id": int(DAY), "field_name": "Day", "field_type": "date", "values": [{"value": MIDNIGHT}]},
    {"field_id": int(ADVANCE), "field_name": "Advance", "field_type": "numeric", "values": [{"value": "1500"}]},
    {"field_id": 1554007, "field_name": "Meta Lead ID", "field_type": "text", "values": [{"value": "77"}]},
]
EVERY = {SOURCE: 2, SERVICE: [13, 11], BRAND: " Synthetic ", NEED: "a\r\nb", DAY: "2026-12-31", ADVANCE: "2500.50"}


def apply(item, body):
    """amoCRM behaviour: named fields are replaced, null clears, the rest stay."""
    fields = {f["field_id"]: f for f in item.get("custom_fields_values") or []}
    for change in body.pop("custom_fields_values", []):
        fields.pop(change["field_id"], None)
        if change["values"] is not None:
            values = copy.deepcopy(change["values"])
            for value in values:
                if custom.EDITABLE[change["field_id"]] == "date":
                    from datetime import datetime
                    value["value"] = int(datetime.fromisoformat(value["value"]).timestamp())
            fields[change["field_id"]] = {"field_id": change["field_id"], "field_name": "F", "values": values}
    item.update(body, custom_fields_values=list(fields.values()) or None)


@pytest.fixture
def deal(case, monkeypatch):
    async def patch(lead_id, changes):
        body = custom.to_remote(copy.deepcopy(changes))
        case.remote.patches.append(copy.deepcopy(body))
        apply(case.remote.item, body)
        case.remote.item["updated_at"] += 1
        return case.remote.item["updated_at"]

    monkeypatch.setattr(case.remote, "patch", patch)
    case.remote.item = lead(custom_fields_values=seller(5) + copy.deepcopy(FILLED))
    asyncio.run(case.store.upsert("leads", case.remote.item, 100))
    asyncio.run(case.store.set_meta("lead_fields", DEFS))
    return case


def send(deal, fields, status=202, **extra):
    body = {"request_id": str(uuid4()), "revision": revision(deal.remote.item),
            "patch": {"custom_fields": fields, **extra}}
    response = deal.client.patch(ROOT + "/leads/101", json=body, headers=HEADERS)
    assert response.status_code == status, response.text
    return body["request_id"]


def value(deal, key):
    return custom.current(deal.remote.item, int(key))


def test_every_type_is_sent_and_confirmed_by_readback(deal):
    key = send(deal, EVERY, name="Synthetic renamed")
    row = dispatch(deal, key)
    assert (row["state"], row["reason"]) == ("applied", "lead_verified_after_send")
    assert {f: value(deal, f) for f in EVERY} == {
        SOURCE: 2, SERVICE: [11, 13], BRAND: "Synthetic", NEED: "a\nb", DAY: "2026-12-31", ADVANCE: "2500.5"}
    assert value(deal, OWNER) == 5  # untouched fields stay
    assert deal.remote.item["name"] == "Synthetic renamed"
    assert len(deal.remote.patches) == 1


def test_clearing_sends_null_and_is_confirmed(deal):
    key = send(deal, {SOURCE: None, SERVICE: [], DAY: None, ADVANCE: ""})
    assert dispatch(deal, key)["state"] == "applied"
    assert [f["values"] for f in deal.remote.patches[0]["custom_fields_values"]] == [None] * 4
    assert value(deal, SOURCE) is value(deal, SERVICE) is value(deal, DAY) is None


def test_value_changed_in_amocrm_with_same_timestamp_is_not_overwritten(deal):
    key = send(deal, {SOURCE: 2})
    deal.remote.item["custom_fields_values"][1]["values"] = [{"value": "Other", "enum_id": 3}]
    row = dispatch(deal, key)
    assert (row["state"], row["reason"]) == ("conflict", "remote_changed")
    assert not deal.remote.patches and value(deal, SOURCE) == 3


def test_ignored_write_is_reported_as_a_mismatch(deal, monkeypatch):
    async def ignored(lead_id, changes):
        deal.remote.item["updated_at"] += 1
        return deal.remote.item["updated_at"]

    monkeypatch.setattr(deal.remote, "patch", ignored)
    assert dispatch(deal, send(deal, {SOURCE: 2}))["reason"] == "readback_mismatch"


@pytest.mark.parametrize("fields", [
    {"1554007": "1"}, {"1563337": "x"}, {"1427563": "https://synthetic.invalid"}, {"999": "x"},
    {SOURCE: 3}, {SOURCE: "1"}, {SOURCE: True}, {SOURCE: [1]}, {SERVICE: 11}, {SERVICE: [11, 77]},
    {ADVANCE: "-1"}, {ADVANCE: "1e5"}, {ADVANCE: "1,5"}, {ADVANCE: "500.000"}, {ADVANCE: 5}, {DAY: "2026-02-30"}, {DAY: "20261231"},
    {BRAND: "x" * 257}, {BRAND: True}, {}, {"abc": "x"}, {BRAND: 1.5}, {BRAND: {"a": 1}}])
def test_unlisted_or_malformed_fields_are_rejected(deal, fields):
    send(deal, fields, 422)
    assert not asyncio.run(deal.store.operations())


def test_option_deleted_in_amocrm_may_stay_selected(deal):
    assert dispatch(deal, send(deal, {SERVICE: [99, 11]}))["state"] == "applied"


def test_without_known_options_nothing_is_editable(deal):
    asyncio.run(deal.store.set_meta("lead_fields", None))
    send(deal, {BRAND: "x"}, 422)
    assert not any("edit" in f for f in deal.client.get(ROOT + "/leads/101").json()["fields"]["main"])


def test_fields_and_note_are_separate_requests():
    with pytest.raises(ValueError):
        LeadPatch.model_validate({"custom_fields": {BRAND: "x"}, "note": "y"})


def test_seller_cannot_hand_the_deal_over(deal):
    for target in (6, 5, None):
        send(deal, {OWNER: target}, 403)
    main = deal.client.get(ROOT + "/leads/101").json()["fields"]["main"]
    assert "edit" not in next(f for f in main if f["id"] == SELLER_FIELD_ID)
    assert not asyncio.run(deal.store.operations())


@pytest.mark.parametrize("target", [6, None])
def test_manager_reassigns_the_seller(deal, target):
    deal.who[0] = Principal("manager", Role.OWNER, "session")
    row = dispatch(deal, send(deal, {OWNER: target}))
    assert row["state"] == "applied" and value(deal, OWNER) == target


def test_lost_reply_after_reassignment_is_recovered_without_resending(deal, monkeypatch):
    deal.who[0] = Principal("manager", Role.OWNER, "session")
    original = deal.remote.patch

    async def lost(*args):
        await original(*args)
        raise TimeoutError("synthetic")

    monkeypatch.setattr(deal.remote, "patch", lost)
    key = send(deal, {OWNER: 6})
    assert dispatch(deal, key)["state"] == "uncertain"
    assert dispatch(deal, key)["reason"] == "matched_after_uncertain"
    assert len(deal.remote.patches) == 1


def test_seller_changed_elsewhere_still_blocks_a_reassignment(deal):
    deal.who[0] = Principal("manager", Role.OWNER, "session")
    key = send(deal, {OWNER: 6})
    deal.remote.item["custom_fields_values"][0]["values"] = [{"value": "S7", "enum_id": 7}]
    assert dispatch(deal, key)["reason"] == "seller_changed"
    assert not deal.remote.patches


def test_card_lists_empty_editable_fields_and_keeps_the_rest_read_only():
    item = {"custom_fields_values": seller(5) + FILLED}
    main = lead_fields(item, DEFS, manager=True)["main"]
    rows = {str(f["id"]): f for f in main}
    assert len(rows) == len(main) == 7
    assert rows[BRAND]["value"] == "" and rows[BRAND]["edit"]["current"] is None
    assert rows[DAY]["edit"]["current"] == "2026-12-15" and rows[ADVANCE]["edit"]["current"] == "1500"
    assert rows[SERVICE]["edit"]["options"][-1] == {"id": 99, "name": "Old"}
    assert rows[OWNER]["edit"]["current"] == 5
    assert [f["name"] for f in lead_fields(item, DEFS)["tracking"]] == ["Meta Lead ID"]


@pytest.mark.asyncio
async def test_options_are_read_page_by_page_and_only_for_listed_fields():
    pages = [{"_links": {"next": {"href": "x"}}, "_embedded": {"custom_fields": [
        {"id": int(SOURCE), "name": "Source", "type": "select",
         "enums": [{"id": 2, "value": "B", "sort": 2}, {"id": 1, "value": "A", "sort": 1}]},
        {"id": int(BRAND), "name": "Type changed", "type": "url"}]}},
        {"_embedded": {"custom_fields": [{"id": 1554007, "name": "Meta Lead ID", "type": "text"},
                                         {"id": int(DAY), "name": "Day", "type": "date", "enums": None}]}}]

    class Client:
        base_url = "https://synthetic-qa.amocrm.ru"

        async def _request_with_auth(self, method, url, *, params, **kwargs):
            return SimpleNamespace(status_code=200, json=lambda: pages[params["page"] - 1])

    rows = await AmoRemote(Client()).lead_fields()
    assert [(r["id"], [o["id"] for o in r["options"]]) for r in rows] == [(int(SOURCE), [1, 2]), (int(DAY), [])]


@pytest.mark.asyncio
async def test_options_refresh_is_throttled_and_never_stops_the_pull(store):
    remote, now, calls = FakeRemote(), [1000], []

    async def fields():
        calls.append(now[0])
        if len(calls) == 2:
            raise RuntimeError("synthetic")
        return DEFS

    remote.lead_fields = fields
    sync = Sync(store, remote, clock=lambda: now[0])
    for moment in (1000, 1100, 2000):
        now[0] = moment
        assert (await sync.run())["state"] == "ready"
    assert calls == [1000, 2000]
    assert await store.meta("lead_fields") == DEFS


@pytest.mark.asyncio
async def test_database_error_while_reading_options_is_retried_as_a_pull(store, monkeypatch):
    from src.services.core.crm.parallel.sync import retryable_pull
    original = store.meta

    async def meta(key, default=None):
        if key == "lead_fields_at":
            raise RuntimeError("hrana: stream not found")
        return await original(key, default)

    monkeypatch.setattr(store, "meta", meta)
    result = await Sync(store, FakeRemote(), writeback=True).run()
    assert result["state"] == "unavailable" and retryable_pull(result)


SCRIPT = SETUP + BOOT + r"""
setImmediate(()=>{
  const run=code=>vm.runInContext(code,context), prop=id=>nodes.get(id);
  context.defs=DEFS;
  run(`selected={id:1,name:"Synthetic",status_id:2,responsible_user_id:4,price:0};
       $("name").value="Synthetic";$("stage").value="2";$("price").value="0";$("owner").disabled=true;
       $("activity-text").value=$("due").value="";
       renderFields({main:defs,tracking:[]});lockFields(false);`);
  const node=(id,index=0)=>run(`fieldInputs.find(f=>f.id===${id}).nodes[${index}]`);
  const patch=()=>JSON.parse(run("JSON.stringify(cardPatch())"));
  assert.throws(patch,/kiritilmadi/);
  node(1).value="2";node(2,0).checked=true;node(3).value=" Yangi ";node(4).value="";node(5).value="1 500 000";
  assert.deepEqual(patch(),{custom_fields:{1:2,2:[11,12],3:"Yangi",4:null,5:"1500000"}});
  for(const typed of ["1,5","500.000"]){node(5).value=typed;assert.throws(patch,/faqat son/);}
  node(5).value="";
  node(1).value="";node(2,0).checked=node(2,1).checked=false;
  assert.deepEqual(patch().custom_fields,{1:null,2:null,3:"Yangi",4:null,5:null});
  node(4).validity={badInput:true};assert.throws(patch,/sanasini/);node(4).validity=undefined;
  prop("activity-text").value="izoh";assert.throws(patch,/alohida/);
  run("lockFields(true)");
  assert.ok(run("fieldInputs.every(f=>f.nodes.every(n=>n.disabled===true))"));
});
process.on("unhandledRejection",e=>{throw e});
"""


def test_card_sends_only_changed_fields():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node runtime unavailable")
    options = [{"id": 11, "name": "A"}, {"id": 12, "name": "B"}]
    defs = [{"id": i, "name": f"F{i}", "value": "", "edit": {"type": kind, "current": now, "options": opts}}
            for i, kind, now, opts in [
                (1, "select", 1, [{"id": 1, "name": "x"}, {"id": 2, "name": "y"}]),
                (2, "multiselect", [12], options), (3, "text", None, []),
                (4, "date", "2026-12-15", []), (5, "numeric", "1500", [])]]
    templates = Path(__file__).resolve().parents[1] / "src/api/crm/templates"
    subprocess.run([node, "-"], input=SCRIPT.replace("=DEFS;", "=" + json.dumps(defs) + ";"),
                   text=True, encoding="utf8", cwd=templates, timeout=15, check=True)
