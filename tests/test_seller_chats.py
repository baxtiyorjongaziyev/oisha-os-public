"""Sellers' own Telegram chats through the Business bot. Synthetic data; nothing here can send."""
import asyncio
import json
import shutil
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.api.rbac import Principal, Role
from src.services.api_server import webhooks
from src.services.core.business_reply import handler
from src.services.core.crm.parallel import chats
from src.services.core.crm.seller_chats import advice, data, intake
from tests.test_parallel_crm import lead, seller
from tests.test_parallel_crm_chats import (  # noqa: F401  (fixtures)
    PATH, Amojo, Remote, card, no_private_policy)
from tests.test_parallel_crm_console import BOOT, SETUP

# Long ids: a short one such as 77 also turns up inside timestamps and hashed keys.
SELLER, OTHER, OWNER, CLIENT = 5_000_000_501, 5_000_000_502, 5_000_000_900, 5_000_000_077
HEAD = {"X-Oisha-CRM": "1", "Origin": "http://testserver"}
NOW = int(time.time())


@pytest.fixture
def world(card, monkeypatch):
    """SELLER owns deal 101; the owner's flow raises if anything of a seller reaches it."""
    monkeypatch.setenv("OISHA_SELLER_CHATS", "1")
    client = card(Remote([]), Amojo([]))
    monkeypatch.setenv("OISHA_CRM_SELLER_ENUM_MAP_JSON", json.dumps({str(SELLER): 5, str(OTHER): 6}))
    card.who[0] = Principal(str(SELLER), Role.SELLER, "session")
    from src.services.core.crm.parallel import runtime
    from src.services.core.crm import team_roster
    from src.settings import settings

    store = asyncio.run(runtime.get_store())

    async def get_store(**_):
        return store
    monkeypatch.setattr(runtime, "get_store", get_store)
    monkeypatch.setattr(data, "_ready", set())
    monkeypatch.setattr(intake, "_waiting", {})
    staff = [SimpleNamespace(tg_user_id=n, role="seller", name="SYNTHETIC seller") for n in (SELLER, OTHER)]
    monkeypatch.setattr(team_roster, "get_active_staff", lambda *a, **k: staff)
    monkeypatch.setattr(settings, "OWNER_ID", OWNER, raising=False)
    from src.api.routes.state import api_state
    monkeypatch.setattr(api_state, "business_connections", {})

    async def unknown(connection_id, client=None):
        return {}
    monkeypatch.setattr(handler, "_resolve_connection", unknown)

    async def never(*args, **kwargs):
        raise AssertionError("a seller's chat reached the owner's flow")
    monkeypatch.setattr(handler, "process_business_message", never)
    monkeypatch.setattr(webhooks, "_note_outgoing_for_handoff", never)
    links = {}

    async def chat_link(number):
        return links.get(number)
    from src.services.core.crm.tg_amo_bridge import runtime as bridge
    monkeypatch.setattr(bridge._store, "get_chat_link", chat_link)
    return SimpleNamespace(client=client, card=card, store=store, links=links, staff=staff)


def send(kind, body):
    return asyncio.run(webhooks.process_telegram_ai_update({"update_id": 1, kind: body}))


def connect(user=SELLER, name="c1", enabled=True):
    return send("business_connection", {"id": name, "user": {"id": user}, "is_enabled": enabled})


def message(n=1, text="SYNTHETIC", sender=CLIENT, chat=CLIENT, connection="c1", at=None, **more):
    return {"message_id": n, "business_connection_id": connection, "date": at or NOW + n, "text": text,
            "from": {"id": sender}, "chat": {"id": chat, "type": "private", "first_name": "SYNTHETIC client"}, **more}


def rows(world, table="seller_chat_messages"):
    async def read():
        return [dict(r) for r in await (await data.store()).sql(f"SELECT * FROM {table}")]
    return asyncio.run(read())


def tie_by_bridge(world):
    item = lead(custom_fields_values=seller(5), _embedded={"contacts": [{"id": 7}]})
    asyncio.run(world.store.upsert("leads", item, 200))
    world.links[CLIENT] = {"linked_lead_id": 101, "linked_contact_id": 7}


@pytest.mark.parametrize("user", [12345, OTHER + 100])
def test_stranger_is_refused_and_leaves_nothing(world, user):
    assert connect(user)["reason"] == "connection_refused"
    from src.api.routes.state import api_state
    assert api_state.business_connections == {}
    api_state.business_connections["c1"] = {"id": "c1", "user": {"id": user}}
    for kind in ("business_message", "edited_business_message"):
        assert send(kind, message())["reason"] == "connection_refused"
    assert rows(world, "seller_chat_accounts") == [] and rows(world) == [] and intake._waiting == {}


def test_switched_off_refuses_a_seller_too(world, monkeypatch):
    monkeypatch.setenv("OISHA_SELLER_CHATS", "0")
    assert connect()["reason"] == "connection_refused"
    assert "can_tie" not in world.client.get(PATH).json()


def test_owner_account_keeps_its_own_flow(world):
    from src.api.routes.state import api_state
    assert connect(OWNER, "own")["handled"] is True
    assert list(api_state.business_connections) == ["own"]
    assert asyncio.run(intake.handle("business_message", {"business_message": message(connection="own")})) is None


def test_unlinked_chat_keeps_no_text_and_only_its_seller_sees_the_name(world):
    connect()
    assert send("business_message", message(text="PRIVATE words"))["reason"] == "not_linked"
    assert rows(world) == [] and "PRIVATE" not in str(intake._waiting)
    path = "/api/crm/parallel/seller-chats/waiting"
    [row] = world.client.get(path).json()["chats"]
    assert row["name"] == "SYNTHETIC client" and str(CLIENT) not in json.dumps(row)
    world.card.who[0] = Principal(str(OTHER), Role.SELLER, "session")
    assert world.client.get(path).json()["chats"] == []
    world.card.who[0] = Principal("owner", Role.OWNER, "session")
    assert world.client.get(path).status_code == 404


def test_bridge_link_stores_both_sides_once(world):
    connect()
    tie_by_bridge(world)
    for update in (message(1), message(1), message(2, "answer", sender=SELLER)):
        assert send("business_message", update)["handled"] is True
    body = world.client.get(PATH).json()
    [chat] = body["chats"]
    assert [(m["id"], m["side"], m["text"]) for m in chat["messages"]] == [
        ("1", "client", "SYNTHETIC"), ("2", "team", "answer")]
    assert chat["reply"]["on"] is False and body["can_tie"] is True
    assert str(SELLER) not in json.dumps(body)


@pytest.mark.parametrize("change", ["other_seller", "closed", "contact"])
def test_doubtful_bridge_link_is_not_used(world, change):
    connect()
    tie_by_bridge(world)
    if change == "contact":
        world.links[CLIENT]["linked_contact_id"] = 8
    else:
        item = lead(custom_fields_values=seller(6 if change == "other_seller" else 5),
                    _embedded={"contacts": [{"id": 7}]}, **({"status_id": 143} if change == "closed" else {}))
        asyncio.run(world.store.upsert("leads", item, 300))
    assert send("business_message", message())["reason"] == "not_linked"
    assert rows(world) == []


def test_edits_and_deletions(world):
    connect()
    tie_by_bridge(world)
    send("business_message", message(1, "first"))
    send("edited_business_message", message(1, "second", edit_date=NOW + 50))
    send("edited_business_message", message(1, "late old edit", edit_date=NOW + 20))
    send("business_message", message(1, "first"))
    assert [r["text"] for r in rows(world)] == ["second"]
    send("deleted_business_messages", {"business_connection_id": "c1", "chat": {"id": CLIENT}, "message_ids": [1, 9]})
    send("business_message", message(1, "first"))
    send("business_message", message(9, "came after its deletion"))
    assert all(r["deleted"] == 1 and r["text"] == "" for r in rows(world))
    assert world.client.get(PATH).json()["chats"][0]["messages"] == []


def test_two_sellers_with_one_client_do_not_mix(world):
    connect()
    connect(OTHER, "c2")
    tie_by_bridge(world)
    send("business_message", message(1, "to first"))
    assert send("business_message", message(1, "to second", connection="c2"))["reason"] == "not_linked"
    assert [(r["seller"], r["text"]) for r in rows(world)] == [(SELLER, "to first")]


@pytest.mark.parametrize("bad", [
    {"chat": {"id": -5, "type": "supergroup"}}, {"chat": {"id": OTHER, "type": "private"}, "from": {"id": OTHER}},
    {"chat": {"id": CLIENT, "type": "private", "username": "x_bot"}}, {"from": {"id": 4}}])
def test_staff_groups_and_bots_are_ignored(world, bad):
    connect()
    assert send("business_message", {**message(), **bad})["reason"] == "not_a_client"
    assert rows(world) == [] and intake._waiting == {}


def test_excluded_person_is_ignored_and_hidden(world, no_private_policy):
    connect()
    tie_by_bridge(world)
    send("business_message", message())
    assert world.client.get(PATH).json()["chats"]
    for policy in ({"user_ids": [str(CLIENT)]}, {"contact_ids": ["7"]}, {"lead_ids": ["101"]}):
        no_private_policy.write_text(json.dumps(policy), encoding="utf-8")
        assert send("business_message", message(2))["handled"] is False
        assert world.client.get(PATH).json()["chats"] == []
        assert world.client.post("/api/crm/parallel/leads/101/seller-chats/1/advice", headers=HEAD).status_code == 404


def test_disconnect_and_dismissal_stop_storing(world):
    connect()
    tie_by_bridge(world)
    connect(enabled=False)
    from src.api.routes.state import api_state
    api_state.business_connections["c1"] = {"id": "c1", "user": {"id": SELLER}}  # a stale cache
    assert send("business_message", message())["reason"] == "connection_refused"
    connect()
    world.staff.clear()
    assert send("business_message", message())["reason"] == "connection_refused"
    assert rows(world) == []


def test_old_text_is_removed(world):
    connect()
    tie_by_bridge(world)
    send("business_message", message(1, at=NOW - 91 * 86400))
    assert rows(world) == []
    from src.services.core.crm.parallel import runtime
    asyncio.run(data.add(world.store, SELLER, CLIENT, 1, "client", "text", "old", NOW - 89 * 86400, 0))
    asyncio.run(world.store.sql("UPDATE seller_chat_messages SET at=?", (NOW - 91 * 86400,)))
    asyncio.run(runtime._expire_seller_chats())
    assert rows(world) == []
    moment = datetime.fromtimestamp(NOW, timezone.utc)  # aiogram passes datetime, the webhook a number
    send("business_message", message(2, at=moment))
    assert rows(world)[0]["at"] == NOW


def test_seller_ties_and_forgets_a_chat(world):
    connect()
    send("business_message", message())
    [row] = world.client.get("/api/crm/parallel/seller-chats/waiting").json()["chats"]
    tie = "/api/crm/parallel/leads/{}/seller-chats/tie"
    assert world.client.post(tie.format(101), json={"key": row["key"]}).status_code == 403
    assert world.client.post(tie.format(999), json={"key": row["key"]}, headers=HEAD).status_code == 404
    assert world.client.post(tie.format(101), json={"key": "0" * 32}, headers=HEAD).status_code == 404
    assert world.client.post(tie.format(101), json={"key": row["key"]}, headers=HEAD).status_code == 200
    send("business_message", message(2, "after"))
    [chat] = world.client.get(PATH).json()["chats"]
    assert [m["text"] for m in chat["messages"]] == ["after"] and chat["mine"] is True
    assert world.client.get(f"{PATH}/{chat['id']}?page=1").json()["messages"] == chat["messages"]
    assert world.client.get(f"{PATH}/seller-99").status_code == 404
    forget = f"/api/crm/parallel/leads/101/seller-chats/{chat['advice']}/forget"
    assert world.client.post(forget, headers=HEAD).status_code == 200
    assert rows(world) == [] and world.client.get(PATH).json()["chats"] == []
    tie_by_bridge(world)  # even a certain amoCRM link does not overrule the seller
    assert send("business_message", message(3))["reason"] == "refused_by_seller"
    send("deleted_business_messages", {"business_connection_id": "c1", "chat": {"id": CLIENT}, "message_ids": [3]})
    assert rows(world) == []
    [row] = world.client.get("/api/crm/parallel/seller-chats/waiting").json()["chats"]
    assert world.client.post(tie.format(101), json={"key": row["key"]}, headers=HEAD).status_code == 200
    assert send("business_message", message(4))["handled"] is True


def test_another_seller_never_sees_the_chat(world):
    connect()
    tie_by_bridge(world)
    send("business_message", message())
    world.card.who[0] = Principal(str(OTHER), Role.SELLER, "session")
    assert world.client.get(PATH).status_code == 404
    for action in ("forget", "advice"):
        assert world.client.post(f"/api/crm/parallel/leads/101/seller-chats/1/{action}", headers=HEAD).status_code == 404


GOOD = "TAHLIL: xohlaydi\nQADAM: savol bering\nJAVOB: Loyihangiz haqida aytib bering"


def test_advice_is_shown_only_on_request_and_asked_once(world, monkeypatch):
    connect()
    tie_by_bridge(world)
    send("business_message", message())
    asked = []

    async def model(prompt, system, providers):
        asked.append(prompt)
        return GOOD
    monkeypatch.setattr(advice.llm, "coach_reply", model)
    world.client.get(PATH)
    assert asked == []
    url = "/api/crm/parallel/leads/101/seller-chats/1/advice"
    first = world.client.post(url, headers=HEAD).json()
    assert first == {"analysis": "xohlaydi", "step": "savol bering", "reply": "Loyihangiz haqida aytib bering"}
    assert world.client.post(url, headers=HEAD).json() == first and len(asked) == 1
    from src.api.crm.routes import parallel_seller_chats
    parallel_seller_chats._advice.clear()


@pytest.mark.parametrize("text", [None, "", "just words", "TAHLIL: a\nQADAM: b"])
def test_unusable_advice_is_an_error(text, monkeypatch):
    async def model(*args):
        return text
    monkeypatch.setattr(advice.llm, "coach_reply", model)
    assert asyncio.run(advice.advise([{"side": "client", "text": "x"}])) is None


def test_ready_reply_with_an_invented_promise_is_held_back(monkeypatch):
    async def model(*args):
        return GOOD + ", 40% chegirma beramiz"
    monkeypatch.setattr(advice.llm, "coach_reply", model)
    result = asyncio.run(advice.advise([{"side": "client", "text": "x"}]))
    assert result["reply"] == "" and "chegirma" in result["held"]


def test_package_has_no_way_to_send():
    for name in ("__init__", "data", "intake", "view", "advice"):
        source = Path(data.__file__).with_name(name + ".py").read_text(encoding="utf-8")
        assert not any(word in source for word in ("sendMessage", "send_message", "_send(", "BotAPI", ".call("))


SCRIPT = SETUP + BOOT + r"""
context.setTimeout=()=>0;context.confirm=()=>true;
const calls=[];
const texts=node=>[node.textContent,...(node.children||[]).flatMap(texts)].filter(Boolean);
const all=node=>[node,...(node.children||[]).flatMap(all)];
context.answer=async (path,options)=>{
  calls.push([options?.method||"GET",path]);
  if(path.endsWith("/waiting"))return {chats:[{key:"k",name:"N",at:1}]};
  if(path.endsWith("/advice"))return {analysis:"A",step:"S",reply:"R"};
  if(path.endsWith("/chats"))return {unclear:0,can_tie:true,chats:[{id:"seller-1",channel:"Telegram, X",problem:"",
    more:false,reply:{on:false,why:"W"},advice:1,mine:true,messages:[{id:"1",at:1,side:"client",text:"T",file:""}]}]};
  return {ok:true};};
vm.runInContext("request=(p,o)=>answer(p,o);detailVersion=5;$('detail').open=true",context);
const root=nodes.get("chats"), button=text=>all(root).find(x=>x.textContent===text && x.onclick);
(async()=>{
  await vm.runInContext("loadChats(1,5)",context);
  assert.ok(all(root).filter(x=>x.onclick).every(x=>x.type==="button"));
  await button("Oishadan maslahat").onclick();
  assert.ok(["A","S","R"].every(t=>texts(root).includes(t)));
  await button("Telegramimdagi suhbatni ulash").onclick();
  await all(root).find(x=>x.textContent?.startsWith("N ·")).onclick();
  await button("Bu mijoz emas").onclick();
  const posts=calls.filter(c=>c[0]==="POST").map(c=>c[1]);
  assert.deepEqual(posts,["/leads/1/seller-chats/1/advice","/leads/1/seller-chats/tie","/leads/1/seller-chats/1/forget"]);
})().catch(e=>{console.error(e);process.exit(1)});
"""


def test_card_tools():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node runtime unavailable")
    templates = Path(chats.__file__).resolve().parents[4] / "api" / "crm" / "templates"
    result = subprocess.run([node, "-e", SCRIPT], cwd=templates, capture_output=True, text=True,
                            encoding="utf-8", timeout=60)
    assert result.returncode == 0, result.stderr
