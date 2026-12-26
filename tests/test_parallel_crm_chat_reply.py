"""Replying from the deal card. The Telegram client is a fake: no test can reach a real person."""
import asyncio
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest

from src.api.rbac import Principal, Role
from src.services.core.business_reply import human_turn
from src.services.core.crm.parallel import chat_replies, chats
from tests.test_parallel_crm import lead, seller
from tests.test_parallel_crm_chats import (  # noqa: F401  (fixtures)
    PATH, Amojo, Remote, card, chat_id, no_private_policy, own_message, talk)
from tests.test_parallel_crm_console import BOOT, SETUP

URL = f"{PATH}/{chat_id(1)}/reply"
HEAD = {"X-Oisha-CRM": "1", "Origin": "http://testserver"}


class Telegram:
    def __init__(self, error=None):
        self.sent, self.error = [], error

    async def get_input_entity(self, peer):
        return peer

    async def send_message(self, peer, text, parse_mode="default"):
        assert parse_mode is None  # the client gets exactly what the seller typed
        assert human_turn.active(peer) and human_turn.lock(peer).locked()
        self.sent.append((peer, text))
        if self.error:
            raise self.error


@pytest.fixture
def telegram(monkeypatch):
    fake = Telegram()
    monkeypatch.setenv("OISHA_CRM_CHAT_REPLY", "1")
    monkeypatch.setattr(chat_replies.outbound, "_locks", {})
    monkeypatch.setattr(chat_replies.outbound, "_MIN_INTERVAL", 0)
    monkeypatch.setattr(human_turn, "_until", {})
    human_turn._locks.clear()
    account = chat_replies.accounts.OWNER
    monkeypatch.setattr(chat_replies.accounts, "OWNER",
                        type(account)(account.key, account.display_name, account.source_external_id, lambda: fake))
    return fake


def body(text="SYNTHETIC **reply**", seen="m1", request_id=None):
    return {"request_id": request_id or str(uuid.uuid4()), "text": text, "seen": seen}


def use(card, remote=None, amojo=None):
    return card(remote or Remote([talk(1)]), amojo or Amojo([own_message(1)]))


def test_off_by_default_even_for_the_owner(card, telegram, monkeypatch):
    client = use(card)
    monkeypatch.delenv("OISHA_CRM_CHAT_REPLY")
    for who in (Principal("seller-a", Role.SELLER, "test"), Principal("owner", Role.OWNER, "test")):
        card.who[0] = who
        assert client.get(PATH).json()["chats"][0]["reply"] == {"on": False, "why": chat_replies.OFF}
        assert client.post(URL, json=body(), headers=HEAD).status_code == 409
    monkeypatch.setenv("OISHA_CRM_CHAT_REPLY", "owner")
    assert client.get(PATH).json()["chats"][0]["reply"]["on"] is True
    card.who[0] = Principal("seller-a", Role.SELLER, "test")
    assert client.post(URL, json=body(), headers=HEAD).status_code == 409
    assert telegram.sent == []


def test_one_press_is_one_message_to_the_client_of_this_chat(card, telegram):
    client, press = use(card), body()
    first = client.post(URL, json=press, headers=HEAD)
    assert first.status_code == 200 and first.json()["state"] == "sent"
    assert client.post(URL, json=press, headers=HEAD).json() == first.json()  # double click or a retry
    assert telegram.sent == [(55, "SYNTHETIC **reply**")]
    assert client.get(f"/api/crm/parallel/leads/101/chat-replies/{press['request_id']}").json()["state"] == "sent"
    again = client.post(URL, json=body(), headers=HEAD)  # same text from a second tab
    assert again.status_code == 409 and "hozirgina" in again.json()["detail"]
    reused = client.post(URL, json=body("other", request_id=press["request_id"]), headers=HEAD)
    assert reused.status_code == 409 and len(telegram.sent) == 1


@pytest.mark.parametrize("error,state", [
    (asyncio.TimeoutError(), "unknown"), (ConnectionError(), "unknown"), (ValueError(), "failed")])
def test_outcome_is_honest_and_unknown_is_never_repeated(card, telegram, error, state):
    telegram.error = error
    client, press = use(card), body()
    answer = client.post(URL, json=press, headers=HEAD).json()
    assert answer == {"state": state, "message": chat_replies.MESSAGES[state]}
    assert client.post(URL, json=press, headers=HEAD).json()["state"] == state
    assert len(telegram.sent) == 1
    assert human_turn.active(55) is (state == "unknown")  # nothing went out: the agent may answer
    fresh = client.post(URL, json=body(), headers=HEAD)
    assert (fresh.status_code, len(telegram.sent)) == ((409, 1) if state == "unknown" else (200, 2))


def test_lost_process_leaves_an_unknown_result():
    row = {"state": "sending", "created_at": 1000}
    assert chat_replies.public(row, 1010)["state"] == "sending"
    assert chat_replies.public(row, 1100)["state"] == "unknown"


@pytest.mark.parametrize("amojo", [
    Amojo(None), Amojo([]), Amojo([own_message(1, client="abc")]), Amojo([own_message(1, client="-55")]),
    Amojo([own_message(1), own_message(2, client="56")])])
def test_uncertain_recipient_gets_nothing(card, telegram, amojo):
    assert use(card, amojo=amojo).post(URL, json=body(), headers=HEAD).status_code == 409
    assert telegram.sent == []


def test_unread_message_must_be_read_first(card, telegram):
    client = use(card, amojo=Amojo([own_message(2), own_message(1)]))
    answer = client.post(URL, json=body(seen="m1"), headers=HEAD)
    assert answer.status_code == 409 and "yangi xabar" in answer.json()["detail"]
    assert telegram.sent == []
    assert client.post(URL, json=body(seen="m2"), headers=HEAD).json()["state"] == "sent"


def test_messages_of_one_second_keep_their_order(card, telegram):
    rows = [own_message(2), own_message(1)]
    for row in rows:
        row["timestamp"] = 1000
    client = use(card, amojo=Amojo(rows))
    shown = client.get(PATH).json()["chats"][0]["messages"]
    assert [m["id"] for m in shown] == ["m1", "m2"]
    assert client.post(URL, json=body(seen=shown[-1]["id"]), headers=HEAD).json()["state"] == "sent"


def test_other_channels_and_other_sellers_are_refused(card, telegram):
    client = use(card, Remote([talk(1, origin="instagram_business")]))
    assert client.post(URL, json=body(), headers=HEAD).json()["detail"] == chat_replies.NOT_HERE
    client = use(card)
    assert client.post(URL, json=body()).status_code == 403  # no CSRF header
    assert client.post(URL, json=body("  "), headers=HEAD).status_code == 422
    assert client.post(URL, json=body("x" * 4097), headers=HEAD).status_code == 422
    press = body()
    card.who[0] = Principal("seller-b", Role.SELLER, "test")
    assert client.post(URL, json=press, headers=HEAD).status_code == 404
    assert telegram.sent == []


def test_deal_given_away_during_the_press_stops_the_send(card, telegram):
    remote = Remote([talk(1)])

    class Slow(Amojo):
        async def history(self, chat, **kwargs):
            remote.item = lead(custom_fields_values=seller(6), _embedded={"contacts": [{"id": 7}]})
            return await super().history(chat, **kwargs)
    client, press = use(card, remote, Slow([own_message(1)])), body()
    assert client.post(URL, json=press, headers=HEAD).status_code == 404
    assert telegram.sent == [] and not human_turn.active(55)
    state = client.get(f"/api/crm/parallel/leads/101/chat-replies/{press['request_id']}")
    assert state.json()["state"] == "failed"
    card.who[0] = Principal("owner", Role.OWNER, "test")  # not the author
    assert client.get(f"/api/crm/parallel/leads/101/chat-replies/{press['request_id']}").status_code == 404


@pytest.mark.asyncio
async def test_agent_stays_silent_while_a_person_answers(monkeypatch):
    from src.services.core.business_reply import handler

    monkeypatch.setattr(human_turn, "_until", {})
    human_turn._locks.clear()
    calls = []

    async def fake(client, payload):
        calls.append(payload)
        return True
    monkeypatch.setattr(handler, "_send", fake)
    async with human_turn.lock(55):
        waiting = asyncio.create_task(handler._send_live(None, {}, "c", 55, "agent"))
        await asyncio.sleep(0)
        human_turn.hold(55)
    assert await waiting is False and calls == []
    assert await handler._send_live(None, {}, "c", 56, "agent") is True
    monkeypatch.setattr(human_turn.time, "monotonic", lambda now=human_turn._until[55]: now + 1)
    assert not human_turn.active(55)


SCRIPT = SETUP + BOOT + r"""
let n=0;context.crypto={randomUUID:()=>"id"+(++n)};context.setTimeout=()=>0;
const calls=[],answers=[];
context.answer=async (path,options)=>{
  if(path.endsWith("/chats"))return {unclear:0,chats:[{id:"c",channel:"Telegram",problem:"",more:false,
    reply:{on:true,why:""},messages:[{id:"m1",at:1,side:"client",text:"T",file:""}]}]};
  calls.push([path,options?.body && JSON.parse(options.body)]);
  const next=answers.shift();if(next instanceof Error)throw next;return next;};
vm.runInContext("request=(p,o)=>answer(p,o);detailVersion=5;$('detail').open=true",context);
const box=()=>nodes.get("chats").children[1].children.find(x=>x.className==="chat-reply");
(async()=>{
  await vm.runInContext("loadChats(1,5)",context);
  const [area,button,status]=box().children;
  assert.equal(button.type,"button");
  await button.onclick();assert.equal(calls.length,0);
  area.value="hello";answers.push(Error("network"));
  await Promise.all([button.onclick(),button.onclick()]);
  assert.equal(calls.length,1);
  assert.deepEqual(calls[0],["/leads/1/chats/c/reply",{request_id:"id1",text:"hello",seen:"m1"}]);
  assert.equal(area.disabled,true);assert.equal(area.value,"hello");
  answers.push(Object.assign(Error("yoʻq"),{status:404}));
  await button.onclick();assert.equal(calls[1][0],"/leads/1/chat-replies/id1");
  answers.push({state:"unknown",message:"U"});
  await button.onclick();assert.equal(calls[2][1].request_id,"id1");
  assert.equal(status.textContent,"U");
  await button.onclick();assert.equal(calls.length,3);assert.equal(area.value,"");assert.equal(area.disabled,false);
  area.value="next";answers.push({state:"sent",message:"S"});
  await button.onclick();assert.equal(calls[3][1].request_id,"id4".replace("4","2"));
  assert.equal(area.value,"");assert.equal(status.textContent,"S");
  area.value="draft";await vm.runInContext("loadChats(1,5)",context);
  assert.equal(box().children[0].value,"draft");
})().catch(e=>{console.error(e);process.exit(1)});
"""


def test_reply_box_never_repeats_a_press_by_itself():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node runtime unavailable")
    templates = Path(chats.__file__).resolve().parents[4] / "api" / "crm" / "templates"
    result = subprocess.run([node, "-e", SCRIPT], cwd=templates, capture_output=True, text=True,
                            encoding="utf-8", timeout=60)
    assert result.returncode == 0, result.stderr
