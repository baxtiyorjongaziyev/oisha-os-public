"""Finish, move and reword a task, and the task list. Synthetic data, no live amoCRM calls."""
import asyncio
import copy
import json
import shutil
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from src.api.crm.navigation import CRM_PAGES
from src.api.rbac import Principal, Role
from src.services.core.crm import team_roster
from src.services.core.crm.parallel import my_tasks
from src.services.core.crm.parallel.remote import RemoteMissing
from src.services.core.crm.parallel.schema import LeadPatch, revision
from tests.test_parallel_crm import lead, seller, store as store
from tests.test_parallel_crm_console import BOOT, SETUP
from tests.test_parallel_crm_write_scope import HEADERS, MAPPING, ROOT, case as case, dispatch

NOON = 1797320400  # 15.12.2026 12:40 Tashkent
MANAGER = Principal("manager", Role.OWNER, "session")


def task(task_id=900, **changes):
    return {"id": task_id, "text": "Synthetic call", "complete_till": NOON, "is_completed": False,
            "updated_at": 50, "entity_id": 101, "entity_type": "leads", "responsible_user_id": 7,
            "result": [], **changes}


@pytest.fixture
def desk(case):
    """The shared deal plus one open task held by a fake amoCRM."""
    case.task, case.sent, case.flat, case.after = task(), [], True, None

    async def request(method, path, **kwargs):
        assert path == "/api/v4/tasks/900"
        if method == "get":
            if case.task is None:
                raise RemoteMissing("amocrm_not_found")
            return copy.deepcopy(case.task)
        case.sent.append(kwargs["json"])
        case.task.update(copy.deepcopy(kwargs["json"]), updated_at=case.task["updated_at"] + 1)
        if case.after:
            case.after()
        receipt = {"id": 900, "updated_at": case.task["updated_at"]}
        return receipt if case.flat else {"_embedded": {"tasks": [receipt]}}

    case.remote.request = request
    asyncio.run(case.store.upsert("tasks", case.task, 100))
    return case


def send(desk, status=202, **change):
    body = {"request_id": str(uuid4()), "revision": revision(desk.remote.item),
            "patch": {"task_update": {"id": 900, "seen_at": 50, **change}}}
    response = desk.client.patch(ROOT + "/leads/101", json=body, headers=HEADERS)
    assert response.status_code == status, response.text
    return body["request_id"]


def mirrored(desk):
    return asyncio.run(desk.store.get("tasks", 900))


def outcome(row):
    return row["state"], row["reason"]


@pytest.mark.parametrize("flat", [True, False])
@pytest.mark.parametrize("change,sent", [
    ({"result": " Synthetic done "}, {"is_completed": True, "result": {"text": "Synthetic done"}}),
    ({"complete_till": NOON + 60}, {"complete_till": NOON + 60}),
    ({"text": "New words"}, {"text": "New words"})])
def test_change_is_sent_once_and_confirmed_by_readback(desk, change, sent, flat):
    desk.flat = flat
    assert outcome(dispatch(desk, send(desk, **change))) == ("applied", "task_verified_after_send")
    assert desk.sent == [sent]
    assert mirrored(desk) == desk.task
    assert not desk.remote.patches and not desk.posts


def test_task_of_a_closed_deal_can_be_finished(desk):
    desk.remote.item["status_id"] = 143
    asyncio.run(desk.store.upsert("leads", desk.remote.item, 100))
    assert dispatch(desk, send(desk, result="Done"))["state"] == "applied"


def test_robot_edit_of_the_deal_does_not_block_the_task(desk):
    key = send(desk, result="Done")
    desk.remote.item.update(updated_at=101, price=5)
    assert dispatch(desk, key)["state"] == "applied"


@pytest.mark.parametrize("change", [{"result": "Mine"}, {"complete_till": NOON + 60}, {"text": "Mine"}])
def test_task_closed_in_amocrm_is_neither_reopened_nor_overwritten(desk, change):
    key = send(desk, **change)
    desk.task.update(is_completed=True, result={"text": "Theirs"}, updated_at=60)
    assert outcome(dispatch(desk, key)) == ("conflict", "task_closed")
    assert not desk.sent and mirrored(desk)["result"] == {"text": "Theirs"}


@pytest.mark.parametrize("theirs", [
    {"complete_till": NOON + 99}, {"text": "Theirs"}, {"updated_at": 51}])
def test_task_edited_in_amocrm_is_not_overwritten(desk, theirs):
    key = send(desk, result="Mine")
    desk.task.update(theirs)
    assert outcome(dispatch(desk, key)) == ("conflict", "task_changed")
    assert not desk.sent


@pytest.mark.parametrize("live", [
    None, task(is_deleted=True), task(entity_id=202), task(entity_type="contacts")])
def test_deleted_or_moved_task_is_not_touched(desk, live):
    key = send(desk, result="Mine")
    desk.task = live
    assert outcome(dispatch(desk, key)) == ("conflict", "task_missing")
    assert not desk.sent


def test_same_result_already_in_amocrm_is_not_sent_again(desk):
    key = send(desk, result="Done")
    desk.task.update(is_completed=True, result={"text": "Done"}, updated_at=60)
    assert outcome(dispatch(desk, key)) == ("applied", "matched_before_send")
    assert not desk.sent


def test_lost_reply_is_recovered_without_a_second_write(desk):
    def lost():
        raise TimeoutError("synthetic")

    desk.after = lost
    key = send(desk, result="Done")
    assert dispatch(desk, key)["state"] == "uncertain"
    assert outcome(dispatch(desk, key)) == ("applied", "matched_after_uncertain")
    assert len(desk.sent) == 1


def test_uncertain_write_that_did_not_land_is_left_for_review(desk):
    def lost():
        desk.task = task()
        raise TimeoutError("synthetic")

    desk.after = lost
    key = send(desk, result="Done")
    dispatch(desk, key)
    assert outcome(dispatch(desk, key)) == ("conflict", "ambiguous_write_review_required")
    assert len(desk.sent) == 1


def test_ignored_write_is_reported_as_a_mismatch(desk):
    desk.after = lambda: desk.task.update(task(updated_at=51))
    assert outcome(dispatch(desk, send(desk, result="Done"))) == ("conflict", "readback_mismatch")


def test_seller_changed_before_sending_blocks_the_task(desk):
    key = send(desk, result="Done")
    desk.remote.item["custom_fields_values"] = seller(6)
    assert outcome(dispatch(desk, key)) == ("conflict", "seller_changed")
    assert not desk.sent


def test_seller_who_lost_access_cannot_finish_a_queued_task(desk, monkeypatch):
    key = send(desk, result="Done")
    monkeypatch.setenv(MAPPING, "{}")
    assert outcome(dispatch(desk, key)) == ("conflict", "actor_access_changed")
    assert not desk.sent


def test_seller_cannot_touch_a_task_of_another_deal(desk):
    asyncio.run(desk.store.upsert("leads", lead(102, custom_fields_values=seller(6)), 100))
    asyncio.run(desk.store.upsert("tasks", task(901, entity_id=102), 100))
    # Through a foreign deal, and through the seller's own deal.
    body = {"request_id": str(uuid4()), "revision": "0" * 64,
            "patch": {"task_update": {"id": 901, "seen_at": 50, "result": "x"}}}
    assert desk.client.patch(ROOT + "/leads/102", json=body, headers=HEADERS).status_code == 404
    send(desk, 409, id=901, result="x")
    assert not asyncio.run(desk.store.operations())


@pytest.mark.parametrize("change", [
    {"seen_at": 49, "result": "x"}, {"id": 999, "result": "x"}])
def test_outdated_or_unknown_task_is_refused(desk, change):
    send(desk, 409, **change)


def test_task_already_closed_in_the_mirror_is_refused(desk):
    asyncio.run(desk.store.upsert("tasks", task(is_completed=True), 100))
    send(desk, 409, text="x")


@pytest.mark.parametrize("change", [
    {}, {"result": " "}, {"text": ""}, {"result": None}, {"complete_till": 0}, {"complete_till": "1"},
    {"result": "x", "text": "y"}, {"is_completed": False}, {"id": 0, "result": "x"}, {"id": True, "result": "x"}])
def test_malformed_changes_are_rejected(desk, change):
    send(desk, 422, **change)


def test_task_change_is_a_request_of_its_own():
    with pytest.raises(ValueError):
        LeadPatch.model_validate({"name": "x", "task_update": {"id": 1, "seen_at": 1, "result": "y"}})


# --- “Mening vazifalarim” ---

def fill(desk, now):
    midnight = my_tasks.day_bounds(now)[1]
    rows = [(1, now - 1, 101), (2, now - 9000, 101), (3, now, 101), (4, midnight - 1, 101), (5, midnight, 101),
            (6, midnight + 86399, 101), (7, midnight + 86400, 101), (8, None, 101), (9, now - 5, 102), (10, now - 5, 103)]
    items = [task(i, complete_till=due, entity_id=parent) for i, due, parent in rows]
    items += [task(11, is_completed=True), task(12, is_deleted=True), task(13, entity_type="contacts"),
              task(14, entity_id=999), task(900, is_deleted=True)]
    asyncio.run(desk.store.upsert_many("tasks", items, 100))
    asyncio.run(desk.store.upsert_many("leads", [
        lead(102, custom_fields_values=seller(6)), lead(103, custom_fields_values=seller(5), is_deleted=True)], 100))


def test_days_are_split_at_tashkent_midnight():
    assert my_tasks.day_bounds(NOON) == [NOON, 1797361200, 1797447600]
    assert my_tasks.day_bounds(1797361199)[1] == 1797361200
    assert my_tasks.day_bounds(1797361200)[1] == 1797447600


def test_groups_and_order(desk):
    fill(desk, NOON)
    scope = (my_tasks_field(), 5)
    found = {g: asyncio.run(my_tasks.page(desk.store, scope, g, 0, now=NOON)) for g in my_tasks.GROUPS}
    assert {g: [i["id"] for i in p["items"]] for g, p in found.items()} == {
        "overdue": [1, 2], "today": [3, 4], "tomorrow": [5, 6], "later": [7, 8]}
    assert found["today"]["counts"] == {"overdue": 2, "today": 2, "tomorrow": 2, "later": 2}


def my_tasks_field():
    from src.services.core.crm.seller_field import SELLER_FIELD_ID
    return SELLER_FIELD_ID


def listing(desk, query="", status=200):
    response = desk.client.get(ROOT + "/my-tasks" + query)
    assert response.status_code == status, response.text
    return response.json()


def freeze(monkeypatch):
    """Task 3 is due exactly now: a real clock turns it overdue one second later."""
    monkeypatch.setattr(my_tasks, "time", SimpleNamespace(time=lambda: NOON))


def test_seller_sees_only_tasks_of_own_deals(desk, monkeypatch):
    freeze(monkeypatch)
    fill(desk, NOON)
    result = listing(desk)
    assert {i["lead_id"] for i in result["items"]} == {101} and result["counts"]["overdue"] == 2
    assert "sellers" not in result and "seller" not in result["items"][0]
    listing(desk, "?seller=6", 403)
    listing(desk, "?seller=5", 403)


def test_manager_sees_everyone_and_can_choose_a_seller(desk, monkeypatch):
    freeze(monkeypatch)
    fill(desk, NOON)
    for member, name in zip(team_roster.get_active_staff(), ("A", "B")):
        member.name = name
    desk.who[0] = MANAGER
    result = listing(desk)
    assert result["counts"]["overdue"] == 3 and result["sellers"] == [{"id": 5, "name": "A"}, {"id": 6, "name": "B"}]
    assert [i["id"] for i in listing(desk, "?seller=6")["items"]] == [9]


def test_other_roles_and_unmapped_sellers_are_refused(desk):
    for who in (Principal("99", Role.SELLER, "session"), Principal("t", Role.TARGETOLOG, "session")):
        desk.who[0] = who
        if who.role is Role.TARGETOLOG and desk.client.get(ROOT + "/snapshot").status_code == 200:
            continue
        listing(desk, status=403)


def test_a_thousand_tasks_are_paged_and_fast(desk):
    asyncio.run(desk.store.upsert_many("leads", [
        lead(i, custom_fields_values=seller(5)) for i in range(1000, 2000)], 100))
    asyncio.run(desk.store.upsert_many("tasks", [
        task(i, complete_till=NOON - i, entity_id=i) for i in range(1000, 2000)], 100))
    asyncio.run(desk.store.upsert_many("tasks", [
        task(i, is_completed=True) for i in range(3000, 8000)], 100))
    started = time.perf_counter()
    first, last = listing(desk), listing(desk, "?offset=1000")
    assert time.perf_counter() - started < 2
    assert first["counts"]["overdue"] == 1001 and len(first["items"]) == 50 and len(last["items"]) == 1


def test_page_opens_on_the_list_and_survives_login(desk):
    page = desk.client.get(ROOT + "/tasks").text
    assert '<body data-view="tasks">' in page and "<h1>Mening vazifalarim</h1>" in page
    assert page.count('aria-current="page"') == 1
    assert 'aria-current="page" href="/api/crm/parallel/tasks"' in page
    board = desk.client.get(ROOT + "/console").text
    assert 'href="/api/crm/parallel/tasks"' in board and '<body data-view="board">' in board
    for asset in ("parallel_my_tasks.css", "parallel_my_tasks.js", "parallel_task_actions.js"):
        assert desk.client.get(ROOT + "/assets/" + asset).status_code == 200
    assert CRM_PAGES[ROOT + "/tasks"] == ROOT + "/tasks"


CARD = SETUP + BOOT + r"""
setImmediate(async()=>{
  const run=code=>vm.runInContext(code,context), prop=id=>nodes.get(id);
  context.sent=[];
  run(`selected={id:1,name:"Synthetic",status_id:2,responsible_user_id:4,price:0};
       $("name").value="Synthetic";$("stage").value="2";$("price").value="0";$("owner").disabled=true;
       $("activity-text").value=$("due").value="";fieldInputs=[];
       sendEdit=async patch=>{sent.push(JSON.stringify(patch))};
       item={id:9,text:"Old",updated_at:50,complete_till:1797320459,is_completed:false};
       renderTasks({tasks:[item,{...item,id:10,is_completed:true}],tasks_total:2});lockFields(false);`);
  assert.equal(prop("tasks").children.length,1);
  const [actions,place]=prop("tasks").children[0].children.slice(-2);
  const press=async(index,edit)=>{
    place.children=[];actions.children[index].onclick();
    const form=place.children[0], save=form.children.find(n=>n.className==="primary");
    edit(form.children);await save.onclick();
    return form.children.at(-1).textContent;
  };
  assert.match(await press(0,()=>{}),/natijasini/);
  await press(0,([result])=>{result.value=" Done ";});
  assert.match(await press(1,()=>{}),/tirilmadi/);
  assert.match(await press(1,([due])=>{due.value="2020-01-01T10:00";}),/tib ketgan/);
  assert.match(await press(1,([due])=>{due.value="";}),/liq kiriting/);
  await press(1,([due,text])=>{due.value="2036-01-01T10:00";text.value="New";});
  prop("name").value="Unsaved";
  assert.match(await press(0,([result])=>{result.value="Done";}),/boshqa/);
  assert.deepEqual(context.sent.map(JSON.parse),[
    {task_update:{id:9,seen_at:50,result:"Done"}},
    {task_update:{id:9,seen_at:50,text:"New",complete_till:Date.parse("2036-01-01T05:00:00Z")/1000}}]);
  assert.equal(run("dueInput(1797320459)"),"2026-12-15T12:40");
  run("lockFields(true)");assert.ok(run("taskButtons.every(n=>n.disabled===true)"));
});
process.on("unhandledRejection",e=>{throw e});
"""

LIST = SETUP + r"""
let calls=[], opened=[];
document.body.dataset={view:"tasks"};
const base=context.fetch, counts={overdue:0,today:51,tomorrow:0,later:0};
context.fetch=async path=>{
  if(!path.includes("/my-tasks"))return base(path);
  calls.push(path);
  const query=new URLSearchParams(path.split("?")[1]), offset=Number(query.get("offset"));
  const items=query.get("group")==="today"?Array.from({length:offset?1:50},(_,i)=>(
    {id:offset+i,text:"T",due:1,lead_id:7,lead_name:"Synthetic",closed:true,seller:"A"})):[];
  return {ok:true,json:async()=>({group:query.get("group"),counts,offset,limit:50,items,sellers:[{id:5,name:"A"}]})};
};
""" + BOOT + r"""
const settle=()=>new Promise(done=>setImmediate(done));
(async()=>{
  for(let i=0;i<5;i++)await settle();
  const list=nodes.get("my-task-list");
  assert.deepEqual(calls.map(c=>new URLSearchParams(c.split("?")[1]).get("group")),["overdue","today"]);
  assert.equal(list.children.length,50);
  assert.equal(nodes.get("my-task-more").hidden,false);
  assert.equal(nodes.get("my-task-seller-box").hidden,false);
  await nodes.get("my-task-more").onclick();
  assert.equal(list.children.length,51);
  assert.equal(nodes.get("my-task-more").hidden,true);
  poll();for(let i=0;i<5;i++)await settle();
  assert.equal(calls.length,3);
  context.openLead=id=>opened.push(id);
  list.children[0].children[0].onclick();
  assert.deepEqual(opened,[7]);
})();
process.on("unhandledRejection",e=>{throw e});
"""


@pytest.mark.parametrize("script", [CARD, LIST], ids=["card", "list"])
def test_browser_behaviour(script):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node runtime unavailable")
    templates = Path(__file__).resolve().parents[1] / "src/api/crm/templates"
    subprocess.run([node, "-"], input=script, text=True, encoding="utf8", cwd=templates, timeout=15, check=True)


def test_task_snapshot_never_leaks_into_the_public_journal(desk):
    key = send(desk, result="Done")
    row = asyncio.run(desk.store.operation(key))
    assert json.loads(row["base"])["task"]["text"] == "Synthetic call"
    card = desk.client.get(ROOT + "/leads/101").json()
    assert set(card["active_operation"]) == {"id", "lead_id", "state", "reason", "created_at", "changed_at"}
