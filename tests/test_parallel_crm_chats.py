"""Client chats inside the deal card. Synthetic fixtures only; no network and nothing is sent."""
import asyncio
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from src.api.rbac import Principal, Role
from src.services.core.crm.parallel import chats
from src.services.core.crm.parallel.remote import RemoteUnavailable
from src.services.core.crm.parallel.store import Store
from tests.test_parallel_crm import FakeRemote, SQLitePool, lead, seller
from tests.test_parallel_crm_console import BOOT, SETUP
from tests.test_parallel_crm_notes import _client

OWN = "amo.ext.1"
PATH = "/api/crm/parallel/leads/101/chats"


def chat_id(n):
    return f"00000000-0000-0000-0000-{n:012d}"


def talk(n, chat=1, contact=7, entity=101, origin=OWN, updated=100):
    return {"talk_id": n, "chat_id": chat_id(chat), "contact_id": contact, "entity_id": entity,
            "entity_type": "lead" if entity else None, "origin": origin, "updated_at": updated}


def own_message(n, incoming=True, text="SYNTHETIC", kind="text", client="55", name="Synthetic"):
    person = {"id": "x", "client_id": client, "name": name, "phone": "+998000000000"}
    row = {"timestamp": 1000 + n, "message": {"id": f"m{n}", "type": kind, "text": text,
                                               "media": "https://synthetic.invalid/file"}}
    row.update({"sender": person} if incoming else {"sender": {"id": "y", "name": "Synthetic"}, "receiver": person})
    return row


class Amojo:
    def __init__(self, rows):
        self.rows, self.calls = rows, []

    async def history(self, chat, *, offset=0, limit=50):
        self.calls.append((chat, offset, limit))
        return None if self.rows is None else self.rows[offset:offset + limit]


class Remote(FakeRemote):
    def __init__(self, talks, messages=None):
        super().__init__()
        self.item = lead(custom_fields_values=seller(5), _embedded={"contacts": [{"id": 7, "is_main": True}]})
        self.talks, self.messages, self.paths = talks, messages, []

    async def request(self, method, path, **kwargs):
        assert method == "get"  # reading never writes
        self.paths.append(path)
        if path == "/api/v4/talks":
            assert kwargs["params"]["filter[contact_id][]"] == [7]
            return {"_embedded": {"talks": self.talks}}
        if self.messages is None:
            raise RemoteUnavailable("amocrm_http_403")
        return {"_embedded": {"messages": self.messages}}


@pytest.fixture(autouse=True)
def no_private_policy(monkeypatch, tmp_path):
    path = tmp_path / "policy.json"
    path.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("CRM_PRIVACY_EXCLUSIONS_PATH", str(path))
    return path


@pytest.fixture
def card(monkeypatch):
    pool = SQLitePool()
    store = Store(pool)
    asyncio.run(store.init())
    asyncio.run(store.upsert("leads", lead(custom_fields_values=seller(5)), 100))
    who = [Principal("seller-a", Role.SELLER, "test")]
    client = _client(store, monkeypatch, who)
    from src.api.crm.routes import parallel_chats as api

    def use(remote, amojo=None):
        monkeypatch.setattr(api.runtime, "get_remote", lambda: remote)
        monkeypatch.setattr(api.bridge, "get_amojo", lambda: amojo)
        return client
    use.who = who
    yield use
    pool.conn.close()


def test_telegram_chat_is_in_order_with_sides_and_without_contact_data(card):
    amojo = Amojo([own_message(3, text="", kind="voice"), own_message(2, incoming=False), own_message(1)])
    response = card(Remote([talk(1)]), amojo).get(PATH)
    body = response.json()
    assert response.headers["cache-control"] == "no-store"
    [chat] = body["chats"]
    assert chat["channel"] == "Telegram" and chat["problem"] == "" and body["unclear"] == 0
    assert [(m["id"], m["side"], m["at"]) for m in chat["messages"]] == [
        ("m1", "client", 1001), ("m2", "team", 1002), ("m3", "client", 1003)]
    assert chat["messages"][2]["text"] == "Ovozli xabar"
    for secret in ("+998", "synthetic.invalid", "client_id", '"55"'):
        assert secret not in response.text


@pytest.mark.parametrize("talks,unclear", [
    ([talk(1, entity=202)], 0),                      # another deal of the same client
    ([talk(1), talk(2, entity=202)], 1),             # one chat, two deals
    ([talk(1, entity=None)], 1),                     # tied to no deal
    ([talk(1), talk(2, origin="telegram")], 1),      # one chat id, two channels
])
def test_chat_without_a_certain_link_is_never_shown(card, talks, unclear):
    amojo = Amojo([own_message(1)])
    body = card(Remote(talks), amojo).get(PATH).json()
    assert body == {"chats": [], "unclear": unclear} and amojo.calls == []
    assert card(Remote(talks), amojo).get(f"{PATH}/{chat_id(1)}").status_code == 404


@pytest.mark.parametrize("talks", [
    [talk(1, contact=8)], [talk(1) | {"chat_id": "../../x"}], [talk(n) for n in range(1, 251)], [None]])
def test_answer_that_proves_nothing_is_an_error_not_an_empty_chat(card, talks):
    assert card(Remote(talks), Amojo([])).get(PATH).status_code == 503


def test_instagram_without_permission_says_why_and_telegram_still_shows(card):
    remote = Remote([talk(1), talk(2, chat=2, origin="instagram_business", updated=200)])
    body = card(remote, Amojo([own_message(1)])).get(PATH).json()
    assert [c["channel"] for c in body["chats"]] == ["Instagram", "Telegram"]
    assert "ruxsat bermagan" in body["chats"][0]["problem"] and body["chats"][0]["messages"] == []
    assert body["chats"][1]["messages"]


def test_instagram_is_read_once_the_permission_is_there(card):
    rows = [{"id": "b", "chat_id": chat_id(2), "type": "outgoing", "message_type": "text", "text": "two",
             "created_at": 20, "author": {"name": "x"}},
            {"id": "a", "chat_id": chat_id(2), "type": "incoming", "message_type": "picture", "text": "one",
             "created_at": 10, "author": {"name": "x"}}]
    talks = [talk(2, chat=2, origin="instagram_business")]
    [chat] = card(Remote(talks, rows)).get(PATH).json()["chats"]
    assert [(m["id"], m["side"], m["file"]) for m in chat["messages"]] == [("a", "client", "Rasm"), ("b", "team", "")]
    rows[0]["chat_id"] = chat_id(9)
    [chat] = card(Remote(talks, rows)).get(PATH).json()["chats"]
    assert chat["messages"] == [] and "oʻqib boʻlmadi" in chat["problem"]


@pytest.mark.parametrize("rows", [None, [own_message(1), own_message(2, client="56")], [{"message": {}}]])
def test_unreadable_history_is_not_reported_as_empty(card, rows):
    [chat] = card(Remote([talk(1)]), Amojo(rows)).get(PATH).json()["chats"]
    assert chat["messages"] == [] and "oʻqib boʻlmadi" in chat["problem"]


def test_older_page(card):
    amojo = Amojo([own_message(n) for n in range(60, 0, -1)])
    client = card(Remote([talk(1)]), amojo)
    [chat] = client.get(PATH).json()["chats"]
    assert chat["more"] is True and len(chat["messages"]) == 50
    older = client.get(f"{PATH}/{chat_id(1)}?page=2").json()
    assert [m["id"] for m in older["messages"]] == [f"m{n}" for n in range(1, 11)] and older["more"] is False
    assert amojo.calls[-1] == (chat_id(1), 50, 50)
    assert client.get(f"{PATH}/{chat_id(1)}?page=999").status_code == 422


def test_seller_reads_only_own_deals_even_right_after_reassignment(card):
    remote, amojo = Remote([talk(1)]), Amojo([own_message(1)])
    client = card(remote, amojo)
    remote.item = lead(custom_fields_values=seller(6), _embedded={"contacts": [{"id": 7}]})
    assert client.get(PATH).status_code == 404
    assert client.get(f"{PATH}/{chat_id(1)}").status_code == 404
    card.who[0] = Principal("seller-b", Role.SELLER, "test")
    assert client.get(PATH).status_code == 404  # the mirror still gives it to seller-a
    assert amojo.calls == [] and remote.paths == []
    card.who[0] = Principal("owner", Role.OWNER, "test")
    assert client.get(PATH).status_code == 200


def test_access_removed_while_reading_hides_the_answer(card):
    class Slow(Amojo):
        async def history(self, chat, **kwargs):
            card.who[0] = Principal("seller-a", Role.SELLER, "changed")
            return await super().history(chat, **kwargs)
    assert card(Remote([talk(1)]), Slow([own_message(1)])).get(PATH).status_code == 403


@pytest.mark.parametrize("policy", [
    {"lead_ids": ["101"]}, {"contact_ids": ["7"]}, {"user_ids": ["55"]}, {"phones": ["998000000000"]},
    {"chat_ids": [chat_id(1)]}, {"chat_names": ["Synthetic"]}])
def test_private_people_are_never_shown(card, no_private_policy, policy):
    no_private_policy.write_text(json.dumps(policy), encoding="utf-8")
    response = card(Remote([talk(1)]), Amojo([own_message(1)])).get(PATH)
    assert response.status_code == 200 and "SYNTHETIC" not in response.text


def test_history_request_is_a_signed_get(monkeypatch):
    from src.services.core.crm.tg_amo_bridge import amojo_client as module

    seen = {}

    class Http:
        def __init__(self, **kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *args): return None

        async def get(self, url, headers, params):
            seen.update(url=url, headers=headers, params=params)
            return seen["answer"]

    class Answer:
        def __init__(self, status, body=None): self.status_code, self.body = status, body
        def json(self): return self.body
    monkeypatch.setattr(module.httpx, "AsyncClient", Http)
    client = module.AmoJoClient.__new__(module.AmoJoClient)
    client.channel_secret, client.scope_id = "synthetic", "scope"
    for answer, expected in ((Answer(200, {"messages": [1]}), [1]), (Answer(204), []), (Answer(403), None),
                             (Answer(200, {}), None), (Answer(200, []), None)):
        seen["answer"] = answer
        assert asyncio.run(client.history("c", offset=50)) == expected
    assert seen["url"].endswith("/v2/origin/custom/scope/chats/c/history") and "X-Signature" in seen["headers"]
    assert seen["params"] == {"offset": 50, "limit": 50}
    client.scope_id = ""
    assert asyncio.run(client.history("c")) is None


SCRIPT = SETUP + BOOT + r"""
const run=code=>vm.runInContext(code,context);
const texts=node=>[node.textContent,...(node.children||[]).flatMap(texts)].filter(Boolean);
const answers=[];let timers=[];
context.setTimeout=fn=>{timers.push(fn)};
context.answer=path=>{const next=answers.shift();if(next instanceof Error)throw next;return {path,...next};};
run("request=async path=>answer(path);detailVersion=5;$('detail').open=true");
const box=nodes.get("chats"), chat=(ids,extra)=>({id:"c",channel:"Telegram",problem:"",more:false,
  messages:ids.map(i=>({id:"m"+i,at:i,side:i%2?"client":"team",text:"T"+i,file:""})),...extra});
(async()=>{
  answers.push({chats:[chat([2,3],{more:true})],unclear:1});
  await run("loadChats(1,5)");
  assert.equal(box.hidden,false);
  assert.deepEqual(texts(box).filter(t=>/^T\d$/.test(t)),["T2","T3"]);
  assert.ok(texts(box).some(t=>t.startsWith("Mijoz ·")) && texts(box).some(t=>t.startsWith("Biz ·")));
  const older=box.children[1].children.find(x=>x.className==="chat-older");
  assert.equal(older.type,"button");
  answers.push(chat([1,2]));
  await older.onclick();
  assert.deepEqual(texts(box).filter(t=>/^T\d$/.test(t)),["T1","T2","T3"]);
  answers.push({chats:[chat([3,4],{more:true})],unclear:0});
  timers.pop()();await new Promise(setImmediate);
  // The authorized snapshot replaces retained pages, including deleted/private messages.
  assert.deepEqual(texts(box).filter(t=>/^T\d$/.test(t)),["T3","T4"]);
  answers.push(Object.assign(Error("gone"),{status:404}));
  timers.pop()();await new Promise(setImmediate);
  assert.equal(texts(box).some(t=>/^T\d$/.test(t)),false);
  run("detailVersion=6");
  for(const tick of timers)tick();
  assert.equal(answers.length,0);
})().catch(e=>{console.error(e);process.exit(1)});
"""


def test_card_script_merges_older_pages_and_replaces_them_on_refresh():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node runtime unavailable")
    templates = Path(chats.__file__).resolve().parents[4] / "api" / "crm" / "templates"
    result = subprocess.run([node, "-e", SCRIPT], cwd=templates, capture_output=True, text=True,
                            encoding="utf-8", timeout=60)
    assert result.returncode == 0, result.stderr
