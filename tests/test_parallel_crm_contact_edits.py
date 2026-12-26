"""Correct a contact and add one to a deal. Synthetic data, no live amoCRM calls."""
import asyncio
import copy
import json
import shutil
import subprocess
from pathlib import Path
from uuid import uuid4

import pytest

from src.api.rbac import Principal, Role
from src.services.core.crm.parallel.contact_schema import clean_phone
from src.services.core.crm.parallel.remote import RemoteMissing, RemoteUnavailable
from src.services.core.crm.parallel.schema import LeadPatch, revision
from tests.test_parallel_crm import lead, seller, store as store
from tests.test_parallel_crm_console import BOOT, SETUP
from tests.test_parallel_crm_write_scope import HEADERS, MAPPING, ROOT, case as case, dispatch

MANAGER = Principal("manager", Role.OWNER, "session")
A, B, NEW = "+998 90 000-00-01", "+998900000002", "+998900000003"
EMAIL = {"field_id": 2, "field_code": "EMAIL", "values": [{"value": "a@example.test", "enum_id": 9}]}
SECRET = "SYNTHETIC-HIDDEN"


def contact(number=9, *values, name="Synthetic", deals=(101,), **changes):
    phones = [{"value": value, "enum_id": 30 + i, "enum_code": "WORK"} for i, value in enumerate(values)]
    fields = [EMAIL] + ([{"field_id": 1, "field_code": "PHONE", "values": phones}] if phones else [])
    return {"id": number, "name": name, "updated_at": 50, "responsible_user_id": 7,
            "custom_fields_values": fields, "_embedded": {"leads": [{"id": i} for i in deals], "tags": []},
            **changes}


class Amo:
    """A small amoCRM: contacts, their links to deals and a search index that can lag."""
    def __init__(self, case):
        self.case, self.contacts, self.sent = case, {}, []
        self.unindexed, self.before, self.after, self.flat = set(), None, None, True

    def put(self, *rows):
        for row in rows:
            self.contacts[row["id"]] = row
            mirror = {**row, "_embedded": {"tags": []}}
            asyncio.run(self.case.store.upsert("contacts", mirror, 100))
        self.relink()

    def relink(self, mirror=True):
        item = self.case.remote.item
        ids = [i for i, row in self.contacts.items() if {"id": 101} in row["_embedded"]["leads"]]
        item["_embedded"] = {"contacts": [{"id": i, "is_main": n == 0} for n, i in enumerate(ids)]}
        if mirror:
            asyncio.run(self.case.store.upsert("leads", item, 100))

    async def request(self, method, path, **kwargs):
        if method == "get" and path == "/api/v4/contacts":
            query = kwargs["params"]["query"]
            rows = [row for i, row in self.contacts.items() if i not in self.unindexed and any(
                query in "".join(filter(str.isdigit, v["value"]))
                for f in row["custom_fields_values"] or [] for v in f["values"])]
            return {"_embedded": {"contacts": copy.deepcopy(rows)} if rows else {}}
        if method == "get":
            row = self.contacts.get(int(path.rsplit("/", 1)[1]))
            if row is None:
                raise RemoteMissing("amocrm_not_found")
            return copy.deepcopy(row)
        body = copy.deepcopy(kwargs["json"])
        self.sent.append((method, path, copy.deepcopy(body)))
        if self.before:
            self.before(path)
        if path.endswith("/link"):
            assert path == "/api/v4/leads/101/link"
            self.contacts[body[0]["to_entity_id"]]["_embedded"]["leads"].append({"id": 101})
            main = [r for r in self.case.remote.item["_embedded"]["contacts"] if r["is_main"]]
            self.case.remote.item["_embedded"]["contacts"].append(
                {"id": body[0]["to_entity_id"], "is_main": not main})
            answer = {"_embedded": {"links": []}}
        elif method == "post":
            row = {**contact(500, deals=()), **body[0]}
            self.contacts[500] = row
            self.unindexed.add(500)
            answer = {"_embedded": {"contacts": [{"id": 500}]}}
        else:
            row = self.contacts[int(path.rsplit("/", 1)[1])]
            for field in body.pop("custom_fields_values", []):
                kept = [f for f in row["custom_fields_values"] or [] if f["field_code"] != field["field_code"]]
                row["custom_fields_values"] = kept + [field]
            row.update(body, updated_at=row["updated_at"] + 1)
            answer = {"id": row["id"], "updated_at": row["updated_at"]}
            if not self.flat:
                answer = {"_embedded": {"contacts": [answer]}}
        if self.after:
            self.after(path)
        return answer


@pytest.fixture
def desk(case, monkeypatch):
    case.amo = Amo(case)
    monkeypatch.setattr(case.remote, "request", case.amo.request)
    case.amo.put(contact(9, A, B))
    return case


def send(desk, patch, status=202):
    body = {"request_id": str(uuid4()), "revision": revision(desk.remote.item), "patch": patch}
    response = desk.client.patch(ROOT + "/leads/101", json=body, headers=HEADERS)
    assert response.status_code == status, response.text
    return body["request_id"]


def update(desk, status=202, **change):
    return send(desk, {"contact_update": {"id": 9, "seen_at": 50, **change}}, status)


def add(desk, status=202, **change):
    return send(desk, {"contact_add": {"phone": NEW, **change}}, status)


def ask(desk, phone=NEW, **extra):
    response = desk.client.post(ROOT + "/leads/101/contact-check", json={"phone": phone, **extra}, headers=HEADERS)
    assert SECRET not in response.text
    return response


def numbers(row):
    return [v["value"] for f in row["custom_fields_values"] if f["field_code"] == "PHONE" for v in f["values"]]


def outcome(row):
    return row["state"], row["reason"]


SWAP = {"phones": [{"old": A, "new": NEW}]}
DONE = ("applied", "contact_verified_after_send")


# --- numbers ---

@pytest.mark.parametrize("typed,clean", [
    ("90 000 00 03", NEW), ("998900000003", NEW), ("+998 (90) 000-00-03", NEW), ("00998900000003", NEW),
    ("+7 900 000 00 00", "+79000000000"), ("007 900 000 00 00", "+79000000000"),
    ("+44 (0)20 0000 0000", "+442000000000"), ("+1 202 555 0100", "+12025550100")])
def test_numbers_become_one_format(typed, clean):
    assert clean_phone(typed) == clean


@pytest.mark.parametrize("typed", [
    "", " ", "123", "900000003 ish", "900000003, 900000004", "79000000000", "+99890000000", "+998000000003",
    "+9989000000031", "+7900000000", "+123456789", "+1234567890123456", "+0123456789012", "8 900 000 00 00"])
def test_unclear_numbers_are_refused(desk, typed):
    with pytest.raises(ValueError):
        clean_phone(typed)
    assert ask(desk, typed).status_code == 422


# --- correcting ---

@pytest.mark.parametrize("flat", [True, False])
def test_one_number_is_corrected_and_everything_else_stays(desk, flat):
    desk.amo.flat = flat
    assert outcome(dispatch(desk, update(desk, **SWAP))) == DONE
    assert desk.amo.sent == [("patch", "/api/v4/contacts/9", {"custom_fields_values": [
        {"field_code": "PHONE", "values": [{"value": NEW, "enum_id": 30}, {"value": B, "enum_id": 31}]}]})]
    assert EMAIL in desk.amo.contacts[9]["custom_fields_values"]
    mirrored = asyncio.run(desk.store.get("contacts", 9))
    assert numbers(mirrored) == [NEW, B] and "leads" not in mirrored["_embedded"]
    assert not desk.remote.patches


def test_name_alone_never_sends_phones(desk):
    assert outcome(dispatch(desk, update(desk, name=" Yangi ism "))) == DONE
    assert desk.amo.sent[0][2] == {"name": "Yangi ism"}
    assert numbers(desk.amo.contacts[9]) == [A, B]


def test_number_is_added_next_to_the_old_ones(desk):
    assert outcome(dispatch(desk, update(desk, phones=[{"old": None, "new": "900000003"}]))) == DONE
    assert numbers(desk.amo.contacts[9]) == [A, B, NEW]


def test_contact_without_a_phone_gets_one(desk):
    desk.amo.put(contact(9, custom_fields_values=None))
    assert outcome(dispatch(desk, update(desk, phones=[{"old": None, "new": NEW}]))) == DONE
    assert numbers(desk.amo.contacts[9]) == [NEW]


@pytest.mark.parametrize("theirs,change,reason", [
    (contact(9, A, B, "+998900000007"), SWAP, "contact_changed"),
    (contact(9, B), SWAP, "contact_changed"),
    (contact(9, A, B, name="Theirs"), {"name": "Mine"}, "contact_changed"),
    (contact(9, A, B, is_deleted=True), SWAP, "contact_missing")])
def test_change_made_in_amocrm_is_not_overwritten(desk, theirs, change, reason):
    key = update(desk, **change)
    desk.amo.contacts[9] = theirs
    assert outcome(dispatch(desk, key)) == ("conflict", reason)
    assert not desk.amo.sent


def test_unrelated_change_in_amocrm_survives(desk):
    key = update(desk, name="Mine")
    desk.amo.contacts[9] = contact(9, A, B, "+998900000007", updated_at=70)
    assert outcome(dispatch(desk, key)) == DONE
    assert numbers(desk.amo.contacts[9]) == [A, B, "+998900000007"]


def test_contact_detached_from_the_deal_is_not_touched(desk):
    key = update(desk, **SWAP)
    desk.remote.item["_embedded"] = {"contacts": []}
    assert outcome(dispatch(desk, key)) == ("conflict", "contact_missing")
    assert not desk.amo.sent


def test_same_change_already_in_amocrm_is_not_sent(desk):
    key = update(desk, **SWAP)
    desk.amo.contacts[9] = contact(9, NEW, B, updated_at=60)
    assert outcome(dispatch(desk, key)) == ("applied", "matched_before_send")
    assert not desk.amo.sent


def lose_reply(desk, on=""):
    def lost(path):
        if on in path:
            raise TimeoutError("synthetic")
    return lost


def test_lost_reply_is_recovered_without_a_second_write(desk):
    desk.amo.after = lose_reply(desk)
    key = update(desk, **SWAP)
    assert dispatch(desk, key)["state"] == "uncertain"
    assert outcome(dispatch(desk, key)) == ("applied", "matched_after_uncertain")
    assert len(desk.amo.sent) == 1


def test_write_that_did_not_land_is_left_for_review(desk):
    desk.amo.before = lose_reply(desk)
    key = update(desk, **SWAP)
    dispatch(desk, key)
    assert outcome(dispatch(desk, key)) == ("conflict", "ambiguous_write_review_required")
    assert len(desk.amo.sent) == 1


def test_lost_number_after_the_write_is_a_mismatch(desk):
    desk.amo.after = lambda path: desk.amo.contacts.update({9: contact(9, NEW)})
    assert outcome(dispatch(desk, update(desk, **SWAP))) == ("conflict", "readback_mismatch")


def test_unreadable_contact_is_retried_not_overwritten(desk):
    key = update(desk, **SWAP)
    desk.amo.contacts[9]["custom_fields_values"] = "broken"
    assert dispatch(desk, key)["state"] == "queued" and not desk.amo.sent


@pytest.mark.parametrize("change,status", [
    ({"seen_at": 49, "name": "x"}, 409), ({"id": 10, "name": "x"}, 409), ({"name": " "}, 422), ({}, 422),
    ({"name": None}, 422), ({"phones": []}, 422), ({"phones": [{"old": "+1", "new": NEW}]}, 409),
    ({"phones": [{"old": A, "new": ""}]}, 422), ({"phones": [{"new": NEW}]}, 422),
    ({"phones": [{"old": A, "new": B}]}, 422), ({"phones": [{"old": None, "new": "900000001"}]}, 422),
    ({"is_deleted": True}, 422)])
def test_wrong_requests_are_refused(desk, change, status):
    update(desk, status, **change)
    assert not asyncio.run(desk.store.operations())


def test_contact_change_is_a_request_of_its_own():
    for extra in ({"name": "x"}, {"note": "x"}, {"contact_add": {"phone": NEW, "name": "x"}}):
        with pytest.raises(ValueError):
            LeadPatch.model_validate({"contact_update": {"id": 9, "seen_at": 1, "name": "x"}, **extra})
    for bad in ({"phone": NEW}, {"phone": NEW, "name": "x", "contact_id": 9}, {"name": "x"}):
        with pytest.raises(ValueError):
            LeadPatch.model_validate({"contact_add": bad})


# --- shared contacts and sellers ---

def share(desk, enum=6, **changes):
    """Contact 9 also belongs to deal 202."""
    refs = {"contacts": [{"id": 9, "is_main": True}]}
    row = lead(202, name=SECRET, custom_fields_values=seller(enum) if enum else None, _embedded=refs, **changes)
    asyncio.run(desk.store.upsert("leads", row, 100))
    desk.amo.contacts[9]["_embedded"]["leads"].append({"id": 202})


def test_card_tells_how_many_other_deals_share_the_contact(desk):
    assert desk.client.get(ROOT + "/leads/101").json()["contact_deals"] == {}
    share(desk)
    response = desk.client.get(ROOT + "/leads/101")
    assert response.json()["contact_deals"] == {"9": 1}
    assert SECRET not in response.text and "202" not in response.text


def test_access_to_a_shared_contact_comes_from_the_deal(desk):
    share(desk)
    assert outcome(dispatch(desk, update(desk, **SWAP))) == DONE
    body = {"request_id": str(uuid4()), "revision": "0" * 64,
            "patch": {"contact_update": {"id": 9, "seen_at": 50, "name": "x"}}}
    assert desk.client.patch(ROOT + "/leads/202", json=body, headers=HEADERS).status_code == 404
    response = desk.client.post(ROOT + "/leads/202/contact-check", json={"phone": NEW}, headers=HEADERS)
    assert response.status_code == 404


def test_two_edits_of_one_shared_contact_do_not_overwrite_each_other(desk):
    share(desk)
    first = update(desk, **SWAP)
    desk.amo.contacts[9] = contact(9, A, "+998900000008", deals=(101, 202), updated_at=60)
    assert outcome(dispatch(desk, first)) == ("conflict", "contact_changed")


@pytest.mark.parametrize("patch", [{"contact_update": {"id": 9, "seen_at": 50, **SWAP}},
                                   {"contact_add": {"phone": NEW, "name": "Second"}}])
def test_seller_who_lost_the_deal_or_access_cannot_write(desk, monkeypatch, patch):
    key = send(desk, patch)
    monkeypatch.setenv(MAPPING, "{}")
    assert outcome(dispatch(desk, key)) == ("conflict", "actor_access_changed")
    monkeypatch.setenv(MAPPING, '{"71":5,"72":6}')
    desk.client.post(f"{ROOT}/operations/{key}/discard", headers=HEADERS)
    key = send(desk, patch)
    desk.remote.item["custom_fields_values"] = seller(6)
    assert outcome(dispatch(desk, key)) == ("conflict", "seller_changed")
    assert not desk.amo.sent


# --- adding ---

def test_new_contact_is_created_once_and_attached(desk):
    assert ask(desk).json() == {"state": "free", "contacts": [], "phone": NEW}
    key = add(desk, name="Second")
    assert outcome(dispatch(desk, key)) == DONE
    create, link = desk.amo.sent
    assert create == ("post", "/api/v4/contacts", [{
        "name": "Second", "responsible_user_id": 7,
        "custom_fields_values": [{"field_code": "PHONE", "values": [{"value": NEW, "enum_code": "MOB"}]}]}])
    assert link[2] == [{"to_entity_id": 500, "to_entity_type": "contacts", "metadata": {"is_main": False}}]
    dispatch(desk, key)
    assert len(desk.amo.sent) == 2
    names = [c["name"] for c in desk.client.get(ROOT + "/leads/101").json()["contacts"]]
    assert names == ["Synthetic", "Second"]


def test_first_contact_of_a_deal_becomes_the_main_one(desk):
    desk.amo.contacts.clear()
    desk.amo.relink()
    assert outcome(dispatch(desk, add(desk, name="First"))) == DONE
    assert desk.amo.sent[1][2][0]["metadata"] == {"is_main": True}


def test_number_already_on_the_deal_is_refused(desk):
    assert ask(desk, "900000001").json()["state"] == "here"
    assert ask(desk, "900000001", contact_id=9).json()["state"] == "free"
    add(desk, 409, phone="900000001", name="Again")


def own_deal(desk, number=303, enum=5, **changes):
    asyncio.run(desk.store.upsert("leads", lead(number, custom_fields_values=seller(enum), **changes), 100))


def test_existing_contact_is_offered_and_attached(desk):
    own_deal(desk)
    desk.amo.put(contact(20, NEW, name="Known", deals=(303,)))
    assert ask(desk).json()["contacts"] == [{"id": 20, "name": "Known", "deals": 1}]
    add(desk, 409, name="Duplicate")
    add(desk, 409, contact_id=9)
    assert outcome(dispatch(desk, add(desk, contact_id=20))) == DONE
    assert [path for _, path, _ in desk.amo.sent] == ["/api/v4/leads/101/link"]


@pytest.mark.parametrize("enum", [6, None])
def test_hidden_client_is_neither_named_nor_attached_by_a_seller(desk, enum):
    asyncio.run(desk.store.upsert("leads", lead(303, name=SECRET, custom_fields_values=seller(enum) if enum else None), 100))
    desk.amo.put(contact(20, NEW, name=SECRET, deals=(303,)))
    assert ask(desk).json() == {"state": "blocked", "contacts": [], "phone": NEW}
    add(desk, 409, name="Duplicate")
    add(desk, 409, contact_id=20)
    desk.who[0] = MANAGER
    response = desk.client.post(ROOT + "/leads/101/contact-check", json={"phone": NEW}, headers=HEADERS)
    assert response.json()["contacts"] == [{"id": 20, "name": SECRET, "deals": 1}]
    assert outcome(dispatch(desk, add(desk, contact_id=20))) == DONE


def test_contact_without_any_deal_is_offered_without_its_name(desk):
    desk.amo.put(contact(20, NEW, name=SECRET, deals=()))
    assert ask(desk).json()["contacts"] == [{"id": 20, "name": None, "deals": 0}]
    assert outcome(dispatch(desk, add(desk, contact_id=20))) == DONE


def test_private_contact_is_not_offered_to_a_seller(desk, monkeypatch, tmp_path):
    policy = tmp_path / "policy.json"
    policy.write_text('{"contact_ids": [20]}', encoding="utf-8")
    monkeypatch.setenv("CRM_PRIVACY_EXCLUSIONS_PATH", str(policy))
    desk.amo.put(contact(20, NEW, name=SECRET, deals=()))
    assert ask(desk).json()["state"] == "blocked"


def test_mirror_covers_a_late_search_index(desk):
    own_deal(desk)
    desk.amo.put(contact(20, NEW, name="Late", deals=(303,)))
    desk.amo.unindexed.add(20)
    assert ask(desk).json()["state"] == "offer"
    desk.amo.contacts[20] = contact(20, "+998900000009", deals=(303,))
    assert ask(desk).json()["state"] == "free"


def test_contact_that_appeared_while_waiting_stops_the_creation(desk):
    key = add(desk, name="Second")
    desk.amo.contacts[20] = contact(20, NEW, deals=())
    assert outcome(dispatch(desk, key)) == ("conflict", "contact_exists")
    assert not desk.amo.sent


@pytest.mark.parametrize("theirs,reason", [
    (None, "contact_missing"), (contact(20, "+998900000009", deals=(303,)), "contact_changed"),
    (contact(20, NEW, deals=(303, 404)), "contact_changed"),
    (contact(20, NEW, name="Other", deals=(303,)), "contact_changed")])
def test_chosen_contact_that_changed_is_not_attached(desk, theirs, reason):
    own_deal(desk)
    desk.amo.put(contact(20, NEW, deals=(303,)))
    key = add(desk, contact_id=20)
    if theirs:
        desk.amo.contacts[20] = theirs
    else:
        del desk.amo.contacts[20]
    assert outcome(dispatch(desk, key)) == ("conflict", reason)
    assert not desk.amo.sent


def test_lost_reply_to_the_link_is_recovered(desk):
    desk.amo.after = lose_reply(desk, "/link")
    key = add(desk, name="Second")
    assert dispatch(desk, key)["state"] == "uncertain"
    assert outcome(dispatch(desk, key)) == ("applied", "matched_after_uncertain")
    assert len(desk.amo.sent) == 2


def test_created_but_not_attached_contact_is_found_next_time(desk):
    desk.amo.before = lose_reply(desk, "/link")
    key = add(desk, name="Second")
    dispatch(desk, key)
    assert outcome(dispatch(desk, key)) == ("conflict", "contact_link_unclear")
    assert len(desk.amo.sent) == 2
    desk.amo.before = None
    desk.amo.unindexed.clear()
    desk.client.post(f"{ROOT}/operations/{key}/discard", headers=HEADERS)
    assert ask(desk).json()["contacts"] == [{"id": 500, "name": None, "deals": 0}]
    assert outcome(dispatch(desk, add(desk, contact_id=500))) == DONE


def test_unavailable_search_never_means_a_new_number(desk, monkeypatch):
    async def broken(*args, **kwargs):
        raise RemoteUnavailable("amocrm_http_500")

    monkeypatch.setattr(desk.remote, "request", broken)
    assert ask(desk).status_code == 503
    add(desk, 503, name="Second")
    assert not asyncio.run(desk.store.operations())


def test_check_needs_the_page_header_and_a_writer(desk):
    path, body = ROOT + "/leads/101/contact-check", {"phone": NEW}
    assert desk.client.post(path, json=body).status_code == 403
    desk.who[0] = Principal("99", Role.SELLER, "session")
    assert desk.client.post(path, json=body, headers=HEADERS).status_code == 403


def test_public_journal_shows_no_name_or_number(desk):
    key = update(desk, name="Yangi", **SWAP)
    row = asyncio.run(desk.store.operation(key))
    assert json.loads(row["base"])["contact"]["phones"] == [A, B]
    active = desk.client.get(ROOT + "/leads/101").json()["active_operation"]
    assert set(active) == {"id", "lead_id", "state", "reason", "created_at", "changed_at"}


CARD = SETUP.replace("return {value", "return {prepend(...a){this.children.unshift(...a)},"
                     "get lastChild(){return this.children.at(-1)},value") + BOOT + r"""
setImmediate(async()=>{
  const run=code=>vm.runInContext(code,context), root=nodes.get("contacts");
  context.sent=[];context.asked=[];context.answer={state:"free",contacts:[]};
  run(`selected={id:1,name:"Synthetic",status_id:2,responsible_user_id:4,price:0};
       $("name").value="Synthetic";$("stage").value="2";$("price").value="0";$("owner").disabled=true;
       $("activity-text").value=$("due").value="";fieldInputs=[];
       sendEdit=async patch=>{sent.push(JSON.stringify(patch))};
       request=async(path,options)=>{const body=JSON.parse(options.body);asked.push([path,body]);return {...answer,phone:"+"+body.phone};};
       person={id:9,name:"Old",updated_at:50,custom_fields_values:[{field_code:"PHONE",values:[{value:"1"},{value:"2"}]}]};
       renderContacts({contacts:[person],companies:[],contact_deals:{9:3}});lockFields(false);`);
  const open=box=>{const [bar,place]=box;bar.children[0].onclick();return place.children[0];};
  const parts=form=>({inputs:form.children.filter(n=>n.maxLength),save:form.children.find(n=>n.className==="primary"),
    status:form.children.find(n=>n.className==="task-form-status")});
  const editor=open(root.children[0].children.slice(-2)), e=parts(editor);
  assert.match(editor.children[0].textContent,/yana 3 ta bitimga/);
  const press=async p=>{await p.save.onclick();return p.status.textContent;};
  assert.match(await press(e),/zgartirilmadi/);
  e.inputs[1].value="";
  assert.match(await press(e),/chirib bo/);
  e.inputs[1].value="7";
  await press(e);
  assert.deepEqual(JSON.parse(context.sent.pop()),{contact_update:{id:9,seen_at:50,phones:[{old:"1",new:"+7"}]}});
  assert.deepEqual(JSON.parse(JSON.stringify(context.asked.pop())),["/leads/1/contact-check",{phone:"7",contact_id:9}]);
  context.answer={state:"blocked",contacts:[]};
  assert.match(await press(e),/yana bosing/);assert.equal(context.sent.length,0);
  assert.equal(await press(e),"");assert.equal(context.sent.length,1);context.sent.length=0;
  const adder=open(root.children.slice(-2)), a=parts(adder), offers=adder.children.at(-1);
  assert.match(await press(a),/ismini/);
  a.inputs[0].value="Second";
  assert.match(await press(a),/raqamini/);
  a.inputs[1].value="5";
  assert.match(await press(a),/Rahbarga/);
  context.answer={state:"here",contacts:[]};
  assert.match(await press(a),/shu bitimdagi/);
  context.answer={state:"offer",contacts:[{id:20,name:null,deals:0}]};
  assert.match(await press(a),/mavjudini/);assert.equal(context.sent.length,0);
  await offers.children[0].onclick();
  assert.deepEqual(JSON.parse(context.sent.pop()),{contact_add:{contact_id:20,phone:"+5"}});
  a.inputs[1].oninput();assert.equal(offers.children.length,0);
  context.answer={state:"free",contacts:[]};
  await press(a);
  assert.deepEqual(JSON.parse(context.sent.pop()),{contact_add:{name:"Second",phone:"+5"}});
  nodes.get("name").value="Unsaved";
  assert.match(await press(a),/boshqa/);assert.equal(context.sent.length,0);
  run("lockFields(true)");assert.ok(run("contactButtons.every(n=>n.disabled===true)"));
});
process.on("unhandledRejection",e=>{throw e});
"""


def test_browser_behaviour():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node runtime unavailable")
    templates = Path(__file__).resolve().parents[1] / "src/api/crm/templates"
    subprocess.run([node, "-"], input=CARD, text=True, encoding="utf8", cwd=templates, timeout=15, check=True)
