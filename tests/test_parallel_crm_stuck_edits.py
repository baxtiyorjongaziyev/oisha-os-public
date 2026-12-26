"""Nobody may believe an edit was saved when it never reached amoCRM. Synthetic data only."""
import asyncio
import json
import shutil
import subprocess
from calendar import timegm
from pathlib import Path
from uuid import uuid4

import pytest

from src.api.rbac import Principal, Role
from src.services.core.crm.parallel import edit_block, edit_watch
from src.services.core.crm.parallel.schema import baseline, revision
from tests.test_parallel_crm import lead, seller, store as store
from tests.test_parallel_crm_console import BOOT, SETUP
from tests.test_parallel_crm_write_scope import HEADERS, NOTE, PATCH, ROOT, TASK, case as case, dispatch, submit


def tashkent(day, hour, minute=0):
    return timegm((2026, 12, day, hour, minute, 0)) - 5 * 3600


class Sender:
    def __init__(self, ok=True):
        self.sent, self.ok = [], ok

    async def __call__(self, text):
        self.sent.append(text)
        return self.ok


def add(store, lead_id, state="queued", created=None, changed=None):
    key = str(uuid4())
    created = created or tashkent(24, 12)
    asyncio.run(store.sql(
        """INSERT INTO parallel_crm_outbox
           (id,lead_id,actor,base,patch,state,reason,created_at,changed_at) VALUES(?,?,?,?,?,?,?,?,?)""",
        [key, lead_id, "synthetic-author", "{}", json.dumps({"name": "Synthetic secret"}), state,
         None, created, changed or created]))
    return key


def watch(store, now, sender, night=False):
    return asyncio.run(edit_watch.check(store, clock=lambda: now, sender=sender, quiet=lambda: night))


def test_conflict_is_reported_once_without_edit_content(store):
    asyncio.run(store.set_meta("account", {"id": 1, "source_url": "https://synthetic.invalid"}))
    sender, now = Sender(), tashkent(24, 12, 1)
    add(store, 101, "conflict")
    assert watch(store, now, sender) == "alerted"
    assert watch(store, now + 900, sender) == "ok"
    assert len(sender.sent) == 1
    text = sender.sent[0]
    assert "https://synthetic.invalid/leads/detail/101" in text and "bekor qiling" in text
    assert "Synthetic" not in text and "synthetic-author" not in text
    add(store, 102, "conflict")
    assert watch(store, now + 1800, sender) == "alerted"
    assert "#102" in sender.sent[1] and "#101" not in sender.sent[1]


@pytest.mark.parametrize("state", ["queued", "sending", "uncertain"])
def test_stuck_edit_counts_from_creation_even_when_retries_refresh_it(store, state):
    sender, start = Sender(), tashkent(24, 12)
    add(store, 101, state, created=start, changed=start + 44 * 60)
    assert watch(store, start + 44 * 60, sender) == "ok"
    assert watch(store, start + 46 * 60, sender) == "alerted"
    assert "kutmoqda" in sender.sent[0]


def test_night_waiting_is_not_a_fault(store):
    sender = Sender()
    add(store, 101, created=tashkent(24, 22, 50))
    add(store, 102, created=tashkent(25, 2))
    assert watch(store, tashkent(25, 6, 59), sender, night=True) == "ok"
    assert watch(store, tashkent(25, 7, 30), sender) == "ok"
    assert watch(store, tashkent(25, 7, 36), sender) == "alerted"  # 10 minutes before the night count
    assert "#101" in sender.sent[0] and "#102" not in sender.sent[0]
    assert watch(store, tashkent(25, 7, 46), sender) == "alerted"
    assert "#102" in sender.sent[1]


def test_conflict_at_night_and_failed_send_are_delivered_later(store):
    sender, now = Sender(), tashkent(25, 1)
    add(store, 101, "conflict", created=now)
    assert watch(store, now, sender, night=True) == "waiting" and not sender.sent
    assert watch(store, tashkent(25, 7), Sender(ok=False)) == "waiting"
    assert watch(store, tashkent(25, 7, 15), sender) == "alerted"


def test_resolved_edits_are_forgotten_and_finished_ones_ignored(store):
    sender, now = Sender(), tashkent(24, 13)
    key = add(store, 101, "conflict")
    add(store, 102, "applied")
    assert watch(store, now, sender) == "alerted"
    asyncio.run(store.state(key, "discarded"))
    assert watch(store, now, sender) == "ok"
    assert asyncio.run(store.meta(edit_watch.ALERTED_KEY)) == []


def test_long_lists_are_cut(store):
    for number in range(1, 13):
        add(store, number, "conflict")
    sender = Sender()
    watch(store, tashkent(24, 13), sender)
    assert "va yana 2 ta" in sender.sent[0]


@pytest.mark.parametrize("change", [
    {"updated_at": 999}, {"price": 77}, {"status_id": 9}, {"name": "Synthetic other"},
])
def test_unrelated_amocrm_change_does_not_cancel_a_waiting_edit(case, change):
    edited = {"status_id": 12} if "name" in change else PATCH
    asyncio.run(case.store.upsert("pipelines", {
        "id": case.remote.item["pipeline_id"], "_embedded": {"statuses": [{"id": 12}]}}, 100))
    key = submit(case, edited)
    case.remote.item.update(change)
    assert dispatch(case, key)["state"] == "applied"
    assert case.remote.patches == [(101, edited)]  # nothing else is sent, so nothing else is lost


@pytest.mark.parametrize("change", [
    {"name": "Synthetic other"}, {"pipeline_id": 99}, {"responsible_user_id": 8}, {"status_id": 142},
])
def test_risky_amocrm_change_still_stops_the_edit(case, change):
    key = submit(case, PATCH)
    case.remote.item.update(change)
    row = dispatch(case, key)
    assert (row["state"], row["reason"]) == ("conflict", "remote_changed")
    assert not case.remote.patches


@pytest.mark.parametrize("patch", [NOTE, TASK])
def test_note_or_task_survives_an_unrelated_change(case, patch):
    key = submit(case, patch)
    case.remote.item.update(updated_at=999, price=77)
    assert dispatch(case, key)["state"] == "applied"
    assert len(case.posts) == 1


def edit(case, patch=PATCH):
    return case.client.patch(ROOT + "/leads/101", headers=HEADERS, json={
        "request_id": str(uuid4()), "revision": revision(case.remote.item), "patch": patch})


@pytest.mark.parametrize("state,text", [
    ("queued", edit_block.WAITING), ("uncertain", edit_block.WAITING), ("conflict", edit_block.REVIEW)])
def test_seller_learns_why_another_edit_blocks_the_deal(case, state, text):
    key = add(case.store, 101, state)
    card = case.client.get(ROOT + "/leads/101", headers=HEADERS)
    assert card.json()["active_operation"] is None
    assert card.json()["edit_block"] == text
    refused = edit(case)
    assert refused.status_code == 409
    assert refused.json()["detail"] == edit_block.NOT_SAVED + text
    for body in (card.text, refused.text):
        assert key not in body and "synthetic-author" not in body and "Synthetic secret" not in body


def test_own_edit_and_manager_see_the_operation_itself(case):
    key = submit(case, PATCH)
    card = case.client.get(ROOT + "/leads/101", headers=HEADERS).json()
    assert card["active_operation"]["id"] == key and card["edit_block"] is None
    assert edit(case).json()["detail"] == edit_block.NOT_SAVED + edit_block.OWN
    case.who[0] = Principal("70", Role.OWNER, "session")
    card = case.client.get(ROOT + "/leads/101", headers=HEADERS).json()
    assert card["active_operation"]["id"] == key and card["edit_block"] is None


def test_database_failure_is_not_blamed_on_another_edit(case, monkeypatch):
    async def broken(*args, **kwargs):
        raise RuntimeError("synthetic")

    monkeypatch.setattr(case.store, "enqueue", broken)
    refused = edit(case)
    assert (refused.status_code, refused.json()["detail"]) == (503, edit_block.UNKNOWN)


def test_saved_edit_is_accepted_when_only_the_answer_failed(case, monkeypatch):
    enqueue = case.store.enqueue

    async def late(*args, **kwargs):
        await enqueue(*args, **kwargs)
        raise RuntimeError("synthetic")

    monkeypatch.setattr(case.store, "enqueue", late)
    saved = edit(case)
    assert saved.status_code == 202 and saved.json()["state"] == "queued"


def test_same_request_id_with_another_patch_is_not_accepted(case, monkeypatch):
    enqueue = case.store.enqueue

    async def raced(request_id, lead_id, actor, base, patch, **kwargs):
        await enqueue(request_id, lead_id, actor, base, {"name": "Synthetic winner"}, **kwargs)
        raise RuntimeError("synthetic")

    monkeypatch.setattr(case.store, "enqueue", raced)
    refused = edit(case)
    assert (refused.status_code, refused.json()["detail"]) == (409, "Request ID conflict")


@pytest.mark.parametrize("patch", [NOTE, TASK])
def test_uncertain_activity_never_claims_nothing_was_sent(case, patch):
    key = submit(case, patch)
    asyncio.run(case.store.state(key, "uncertain", "write_outcome_unknown"))
    case.remote.item.update(responsible_user_id=8, updated_at=999)
    assert dispatch(case, key)["reason"] == "manual_review_required"
    assert not case.posts


def test_task_stops_when_the_deal_is_renamed_during_the_check(case, monkeypatch):
    key = submit(case, TASK)

    async def slow(*args, **kwargs):
        case.remote.item["name"] = "mijoz emas"
        return False, ""

    monkeypatch.setattr("src.services.core.crm.non_client_filter.is_lead_marked_as_non_client", slow)
    assert dispatch(case, key)["reason"] == "remote_changed"
    assert not case.posts


def test_baseline_keeps_every_guard():
    item = lead(custom_fields_values=seller(5))
    assert {"pipeline_id", "responsible_user_id", "seller_enum", "status_id"} <= set(baseline(item))


SCRIPT = SETUP + r"""
const prop=id=>nodes.get(id);
let submit, current=null, block=null, locks=[], refuse=null;
prop("edit").addEventListener=(name,fn)=>{if(name==="submit")submit=()=>fn({preventDefault(){}});};
prop("detail").addEventListener=()=>{};
prop("detail").showModal=()=>{prop("detail").open=true;};
prop("name").focus=()=>{};
const op=(state,reason)=>({id:"own",state,reason,lead_id:1,changed_at:2,created_at:1});
const json=body=>({ok:true,json:async()=>body});
const run=code=>vm.runInContext(code,context);
context.crypto={randomUUID:()=>"d5249ce1-8b03-4426-b50d-a5dd5d61d00f"};
context.fetch=async(path,options)=>{
  if(path.includes("/snapshot?")){
    const now=Math.floor(Date.now()/1000);
    return json({enabled:true,writeback:true,can_manage:false,can_write:true,seller_view:true,
      leads_fresh:true,leads_checked_at:now,sync:{state:"ready",checked_at:now},pipelines:[],users:[],
      leads:[{id:1,name:"Synthetic",status_id:2,pipeline_id:3}],offset:0,loaded_total:1,limit:200,
      operations:[],active_operations:locks,focus_visible:true,tracked_operation:null,
      operation_page:{offset:0,limit:100,total:0,active:0,review:0,verified:0,last_verified:null}});
  }
  if(options.method==="PATCH")return {ok:false,status:409,json:async()=>({detail:refuse})};
  if(path.endsWith("/notes"))return json({notes:[]});
  return json({lead:{id:1,name:"Synthetic",status_id:2,pipeline_id:3,price:null},contacts:[],tasks:[],tasks_total:0,
    active_operation:current,edit_block:block});
};
""" + BOOT + r"""
const status=()=>prop("edit-status").textContent;
setImmediate(async()=>{
  await run("load()");
  block="Synthetic block";await run("openLead(1)");
  assert.equal(status(),"Synthetic block");
  assert.equal(prop("save").disabled,true);
  assert.equal(prop("name").readOnly,true);
  assert.equal(prop("edit-reset").hidden,false);
  block=null;
  for(const [state,reason,text] of [
    ["queued","quiet_hours_deferred",/07:00.*Hali amoCRMʼga yozilmagan/],
    ["uncertain","write_outcome_unknown",/hali tasdiqlanmagan/],
    ["conflict","remote_changed",/Oʻzgarish amoCRMʼga yozilmagan.*bekor qilib/],
    ["conflict","readback_mismatch",/solishtiring/]]){
    current=op(state,reason);await run("openLead(1)");
    assert.match(status(),text);
    assert.doesNotMatch(status(),/\.\./);
  }
  current=null;refuse="Synthetic refusal";await run("openLead(1)");
  prop("name").value="Synthetic draft";await submit();
  assert.equal(status(),"Synthetic refusal");
  await run("load()");await run("load()");
  assert.equal(status(),"Synthetic refusal");
  assert.equal(prop("name").value,"Synthetic draft");
  assert.equal(prop("save").disabled,true);
  locks=[op("queued",null)];await run("load()");
  assert.match(status(),/^Synthetic refusal .*yuborish kutilmoqda/);
});
"""


def test_card_shows_the_reason_and_keeps_a_refusal_visible():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node runtime unavailable")
    templates = Path(__file__).resolve().parents[1] / "src/api/crm/templates"
    subprocess.run([node, "-"], input=SCRIPT, text=True, encoding="utf8", cwd=templates, timeout=15, check=True)
