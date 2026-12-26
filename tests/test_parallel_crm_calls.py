"""Call recordings in the deal card. Synthetic fixtures only, no real audio or addresses."""
import asyncio
import shutil
import subprocess
from pathlib import Path

import pytest
import requests

from src.api.rbac import Principal, Role
from src.api.crm.routes import parallel_calls as calls
from src.services.core.crm.parallel.remote import RemoteMissing
from tests.test_parallel_crm import FakeRemote, lead, seller, store  # noqa: F401
from tests.test_parallel_crm_notes import _client

HOST = "synthetic.moizvonki.ru"
LINK = f"https://{HOST}/calls/recordings/synthetic/1.mp3"
URL = "/api/crm/parallel/leads/101/calls/42/recording"
TEXT = "/api/crm/parallel/leads/101/calls/42/transcript"
OWNER = Principal("owner", Role.OWNER, "test")
SELLER_A = Principal("seller-a", Role.SELLER, "test")


class Remote(FakeRemote):
    def __init__(self, link=LINK, **note):
        super().__init__()
        self.item = lead(custom_fields_values=seller(5), _embedded={"contacts": [{"id": 9}]})
        self.owner = "leads/101"
        self.found = []
        self.note = {"id": 42, "entity_id": 101, "note_type": "call_in",
                     "params": {"link": link, "uniq": "777", "duration": 9}, **note}

    async def request(self, method, path, **kwargs):
        if path == "/api/v4/contacts/9/notes":
            assert kwargs["params"]["filter[note_type][]"] == ["call_in", "call_out"]
            return {"_embedded": {"notes": self.found}}
        assert (method, path) == ("get", f"/api/v4/{self.owner}/notes/42")
        if isinstance(self.note, Exception):
            raise self.note
        return self.note


class Answer:
    def __init__(self, status=200, body=b"SYNTHETIC-AUDIO", **headers):
        self.status_code, self.body = status, body
        self.headers = {"Content-Type": "audio/mpeg", **{k.replace("_", "-"): v for k, v in headers.items()}}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def iter_content(self, size):
        yield self.body


@pytest.fixture
def panel(store, monkeypatch):  # noqa: F811
    asyncio.run(store.upsert("leads", lead(custom_fields_values=seller(5)), 100))
    monkeypatch.setattr(calls, "_host", lambda: HOST)

    def build(principal=OWNER, remote=None, answer=None):
        client = _client(store, monkeypatch, [principal])
        monkeypatch.setattr(calls.runtime, "get_remote", lambda: remote or Remote())
        sent = []

        def get(url, **kwargs):
            sent.append((url, kwargs))
            if isinstance(answer, Exception):
                raise answer
            return answer or Answer()
        monkeypatch.setattr(calls.requests, "get", get)
        return client, sent
    return build


def test_owner_and_own_seller_hear_the_recording(panel):
    for principal in (OWNER, SELLER_A):
        client, sent = panel(principal)
        got = client.get(URL)
        assert got.status_code == 200 and got.content == b"SYNTHETIC-AUDIO"
        assert got.headers["content-type"] == "audio/mpeg"
        assert got.headers["accept-ranges"] == "bytes" and got.headers["cache-control"] == "no-store"
        assert "moizvonki" not in str(got.headers)
        assert sent[0][0] == LINK and sent[0][1]["allow_redirects"] is False


def test_seeking_is_forwarded_and_garbage_ranges_are_not(panel):
    client, sent = panel(answer=Answer(206, b"DIO", Content_Range="bytes 12-14/15"))
    got = client.get(URL, headers={"Range": "bytes=12-14"})
    assert got.status_code == 206 and got.content == b"DIO"
    assert got.headers["content-range"] == "bytes 12-14/15"
    assert sent[0][1]["headers"]["Range"] == "bytes=12-14"
    client, sent = panel()
    assert client.get(URL, headers={"Range": "bytes=0-1,5-6"}).status_code == 200
    assert "Range" not in sent[0][1]["headers"]
    client, _ = panel(answer=Answer(416, b"", Content_Range="bytes */15"))
    got = client.get(URL, headers={"Range": "bytes=99-"})
    assert got.status_code == 416 and got.headers["content-range"] == "bytes */15"


@pytest.mark.parametrize("path", [URL, TEXT])
def test_no_access_means_no_request_to_the_source(panel, path):
    for principal, code in ((None, 401), (Principal("seller-b", Role.SELLER, "test"), 404),
                            (Principal("ads", Role.TARGETOLOG, "test"), 403),
                            (Principal("viewer", Role.VIEWER, "test"), 403)):
        client, sent = panel(principal)
        assert client.get(path).status_code == code
        assert not sent
    moved = Remote()
    moved.item = lead(custom_fields_values=seller(6))  # reassigned in amoCRM since the last pull
    client, sent = panel(SELLER_A, moved)
    assert client.get(path).status_code == 404 and not sent


@pytest.mark.parametrize("change", [{"entity_id": 102}, {"id": 43}, {"note_type": "common"}, {"params": None}])
@pytest.mark.parametrize("path", [URL, TEXT])
def test_a_note_of_another_deal_or_type_is_refused(panel, change, path):
    client, sent = panel(remote=Remote(**change))
    assert client.get(path).status_code == 404 and not sent


@pytest.mark.parametrize("path", [URL, TEXT])
def test_contact_call_needs_a_contact_of_this_deal(panel, monkeypatch, path):
    from src.database_pool import db_pool

    async def execute(self, sql, params=None):
        return [{"transcript": "SYNTHETIC"}]
    monkeypatch.setattr(type(db_pool), "execute", execute)
    remote = Remote(entity_id=9)
    remote.owner = "contacts/9"
    client, _ = panel(SELLER_A, remote)
    assert client.get(path + "?contact=9").status_code == 200
    client, sent = panel(SELLER_A, remote)
    assert client.get(path + "?contact=10").status_code == 404
    assert client.get(path + "?contact=0").status_code == 422 and not sent
    detached = Remote(entity_id=9)
    detached.item = lead(custom_fields_values=seller(5))
    assert panel(SELLER_A, detached)[0].get(path + "?contact=9").status_code == 404


def _found(note_id, created, uniq, **params):
    return {"id": note_id, "entity_id": 9, "note_type": "call_out", "created_at": created,
            "params": {"uniq": uniq, "duration": 9, "link": LINK, "phone": "SYNTHETIC-PHONE", **params}}


def test_contact_calls_are_listed_once_without_private_fields(panel, store):  # noqa: F811
    asyncio.run(store.upsert("notes", {"id": 5, "entity_id": 101, "note_type": "call_out",
                                       "created_at": 300, "params": {"duration": 9}}, 100))
    remote = Remote()
    remote.found = [_found(1, 100, "a"), _found(2, 101, "a"), _found(3, 200, "b"), _found(4, 300, "c"),
                    {**_found(6, 400, "d"), "note_type": "common"}]
    client, _ = panel(SELLER_A, remote)
    got = client.get("/api/crm/parallel/leads/101/calls")
    assert [c["id"] for c in got.json()["calls"]] == [1, 3]
    assert got.json()["calls"][0] == {"id": 1, "created_at": 100, "type": "call_out", "text": "",
                                      "call": {"direction": "out", "duration": 9}, "contact_id": 9}
    assert "moizvonki" not in got.text and "SYNTHETIC-PHONE" not in got.text


def test_contact_calls_follow_deal_access(panel):
    path = "/api/crm/parallel/leads/101/calls"
    assert panel(Principal("seller-b", Role.SELLER, "test"))[0].get(path).status_code == 404
    assert panel(Principal("ads", Role.TARGETOLOG, "test"))[0].get(path).status_code == 403
    moved = Remote()
    moved.item = lead(custom_fields_values=seller(6))
    assert panel(SELLER_A, moved)[0].get(path).status_code == 404


@pytest.mark.parametrize("link", [
    "https://evil.invalid/calls/recordings/a.mp3", "http://" + LINK[8:], "https://127.0.0.1/calls/recordings/a.mp3",
    f"https://{HOST}.evil.invalid/calls/recordings/a.mp3", f"https://{HOST}@evil.invalid/calls/recordings/a.mp3",
    "https://other.moizvonki.ru/calls/recordings/a.mp3", f"https://{HOST}:8443/calls/recordings/a.mp3",
    f"https://{HOST}/calls/recordings/../../accounts", f"https://{HOST}/accounts/login/", ["x"]])
def test_unknown_addresses_are_never_fetched(panel, link):
    client, sent = panel(remote=Remote(link))
    got = client.get(URL)
    assert got.status_code == 404 and "notanish manzil" in got.json()["detail"]
    assert "invalid" not in got.text and not sent


@pytest.mark.parametrize("remote,answer,code", [
    (Remote(link=None), None, 404), (Remote(link=""), None, 404),
    (None, Answer(404, Content_Type="text/html"), 404),
    (None, Answer(200, b"<html>", Content_Type="text/html; charset=utf-8"), 404),
    (None, Answer(302, b"", Location="https://evil.invalid/"), 404),
    (None, Answer(200, b""), 404), (None, Answer(200, b"x" * calls.PLACEHOLDER_BYTES), 404),
    (None, Answer(206, b"x", Content_Range=f"bytes 0-0/{calls.PLACEHOLDER_BYTES}"), 404),
    (None, Answer(206, b"x"), 503), (None, Answer(500), 503), (None, Answer(429), 503),
    (None, requests.ReadTimeout("synthetic " + LINK), 503)])
def test_missing_audio_has_a_clear_message(panel, caplog, remote, answer, code):
    client, _ = panel(remote=remote, answer=answer)
    got = client.get(URL)
    assert got.status_code == code
    assert got.json()["detail"] == (calls.MISSING if code == 404 else calls.BUSY)
    assert HOST not in got.text and HOST not in caplog.text


def test_oversized_recording_and_amocrm_failures(panel, monkeypatch):
    monkeypatch.setattr(calls, "MAX_BYTES", 5)
    client, _ = panel()
    assert client.get(URL).status_code == 413
    gone, down = Remote(), Remote()
    gone.note, down.note = RemoteMissing("synthetic"), RuntimeError("synthetic outage")
    assert panel(remote=gone)[0].get(URL).status_code == 404
    assert panel(remote=down)[0].get(URL).status_code == 503


def test_transcript_comes_only_from_the_same_deal(panel, monkeypatch):
    from src.database_pool import db_pool
    asked = []

    async def execute(self, sql, params=None):
        asked.append(params)
        return [{"transcript": "SYNTHETIC suhbat"}] if len(asked) == 1 else []
    monkeypatch.setattr(type(db_pool), "execute", execute)
    client, sent = panel(SELLER_A)
    assert client.get(TEXT).json() == {"text": "SYNTHETIC suhbat"}
    assert asked == [["777"]] and not sent
    assert client.get(TEXT).status_code == 404

    async def broken(self, sql, params=None):
        raise RuntimeError("synthetic")
    monkeypatch.setattr(type(db_pool), "execute", broken)
    assert client.get(TEXT).status_code == 503


def test_player_asset_is_served_and_loads_before_the_card(panel):
    client, _ = panel()
    script = client.get("/api/crm/parallel/assets/parallel_calls.js")
    assert script.status_code == 200 and "moizvonki" not in script.text.lower()
    page = client.get("/api/crm/parallel/console").text
    assert 0 < page.index("parallel_calls.js") < page.index("parallel_card.js")


PLAYER = r"""
const assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const made=[];
function node(tag){
  const n={tag,children:[],on:{},isConnected:true,setAttribute(){},pause(){n.paused=true;},play:async()=>{},
    addEventListener(name,fn){n.on[name]=fn;},append(...c){n.children.push(...c);},prepend(...c){n.children.unshift(...c);},
    remove(){n.isConnected=false;}};
  made.push(n);return n;
}
const asked=[];
const document={getElementById:()=>null,querySelectorAll:()=>[]};
const context=vm.createContext({document,API:"/api/crm/parallel",
  el(tag,text,cls){const n=node(tag);n.textContent=text;n.className=cls;return n;},
  fetch:async(url,options)=>{asked.push([url,options.headers.Range]);
    return {ok:false,status:404,json:async()=>({detail:"SYNTHETIC yozuv yoq"})};}});
vm.runInContext(fs.readFileSync("parallel_calls.js","utf8"),context);
(async()=>{
  context.callPlayer(7,{id:8,call:{duration:0}});
  assert.ok(!made.some(n=>n.tag==="button"||n.tag==="audio"));
  assert.equal(context.callPath(7,{id:8,contact_id:9},"recording"),"/leads/7/calls/8/recording?contact=9");
  context.callPlayer(7,{id:8,call:{duration:30}});
  assert.ok(!made.some(n=>n.tag==="audio"));  // nothing loads before the press
  const button=made.find(n=>n.tag==="button");
  button.on.click();
  const audio=made.find(n=>n.tag==="audio");
  assert.equal(audio.src,"/api/crm/parallel/leads/7/calls/8/recording");
  assert.equal(button.disabled,true);
  await audio.on.error();
  assert.deepEqual(asked,[[audio.src,"bytes=0-0"]]);
  assert.ok(made.some(n=>n.textContent==="SYNTHETIC yozuv yoq"));
  assert.equal(button.disabled,false);
  audio.on.timeupdate();
  assert.equal(audio.paused,true);  // a detached player never keeps talking
})().catch(e=>{console.error(e);process.exit(1);});
"""


def test_player_loads_only_on_press_and_explains_a_missing_recording():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node runtime unavailable")
    templates = Path(__file__).resolve().parents[1] / "src" / "api" / "crm" / "templates"
    subprocess.run([node, "-"], input=PLAYER, text=True, encoding="utf8", cwd=templates, timeout=10, check=True)
