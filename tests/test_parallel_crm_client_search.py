"""Client search in the CRM panel. Every contact, number and deal here is made up."""
import asyncio
import logging
import shutil
import subprocess
from pathlib import Path

import pytest

from src.services.core.crm.parallel.lead_search import _match
from tests.test_parallel_crm import SELLER, lead, seller, store  # noqa: F401
from tests.test_parallel_crm_console import BOOT, SETUP

PATH = "/api/crm/parallel/snapshot"
HEADERS = {"X-Oisha-CRM": "1", "Origin": "http://testserver"}
PHONE = "+998 90 000-12-34"


def contact(entity_id, name, *phones):
    return {"id": entity_id, "name": name, "custom_fields_values": [
        {"field_id": 1, "field_code": "EMAIL", "values": [{"value": "5678@example.test"}]},
        {"field_id": 2, "field_code": "PHONE", "values": [{"value": p} for p in phones]}]}


def linked(entity_id, name, contacts=(), **changes):
    return lead(entity_id, name=name, _embedded={"contacts": [{"id": c} for c in contacts]}, **changes)


def fill(store):  # noqa: F811
    async def run():
        for item in (contact(501, "Gʻayrat Sinovov", PHONE), contact(502, "СИНОВ Тест", "900007788"),
                     contact(503, None, "+998900005555, +998 91 000 66 77"),
                     {**contact(504, "Oʻchirilgan", PHONE), "is_deleted": True}):
            await store.upsert("contacts", item, 100)
        for item in (
            linked(101, "Logo ishi", [501], custom_fields_values=seller(5)),
            linked(102, "Brend kitobi", [501], pipeline_id=2, status_id=143, custom_fields_values=seller(6)),
            linked(103, "Sayt", [502], pipeline_id=3, status_id=142, custom_fields_values=seller(6)),
            linked(104, "Bitim: +998 93 000 44 33", [503], custom_fields_values=seller(5)),
            linked(105, "Yetim", [504], custom_fields_values=seller(5)),
            linked(106, "Logo eski", [501], is_deleted=True, custom_fields_values=seller(5)),
        ):
            await store.upsert("leads", item, 100)
    asyncio.run(run())


def found(store, query, **scope):  # noqa: F811
    rows, total = asyncio.run(store.entities("leads", query=query, **scope))
    assert total == len(rows)
    return [row["id"] for row in rows]


@pytest.mark.parametrize("query", [
    PHONE, "998900001234", "+998900001234", "900001234", "90 000 12 34", "(90) 000-12-34",
    "00998900001234", "0001234", "1234", " 12 34 ", "+998 90 0001", "90 000 1"])
def test_phone_in_any_form_finds_open_and_closed_deals(store, query):  # noqa: F811
    fill(store)
    assert found(store, query) == [102, 101]


@pytest.mark.parametrize("query,ids", [
    ("5555", [104]), ("910006677", [104]),            # two numbers in one field
    ("4433", [104]), ("930004433", [104]),            # a number written in the deal name
    ("00012", [102, 101]), ("234", []), ("0012", []), ("5678", []),          # too short, middle digits, e-mail
    ("gʻayrat", [102, 101]), ("G'AYRAT", [102, 101]), ("g‘ay", [102, 101]),
    ("sinovov g`ayrat", [102, 101]), ("синов", [103]),
    ("brend", [102]), ("gʻayrat logo", [101]), ("gʻayrat sayt", []),
    ("103", [103]), ("#103", [103]), ("№ 103", [103]), ("Bitim #103", [103]), ("10", []),
    ("oʻchirilgan", []), ("106", []), ("%", []), ("_", []), ("null", [])])
def test_names_numbers_and_misses(store, query, ids):  # noqa: F811
    fill(store)
    assert found(store, query) == ids


def test_seller_scope_covers_rows_and_total(store):  # noqa: F811
    fill(store)
    assert found(store, "1234", field_enum=(SELLER, 5)) == [101]
    assert found(store, "1234", field_enum=(SELLER, 6)) == [102]
    for query in ("7788", "синов", "Sayt", "103"):
        assert found(store, query, field_enum=(SELLER, 5)) == []


def test_malformed_rows_do_not_break_search():
    rows = [{"kind": "contacts", "id": 1, "name": 5, "extra": '[1,{"field_code":"PHONE","values":[null,{"value":null}]}]'},
            {"kind": "contacts", "id": 2, "name": None, "extra": "{"},
            {"kind": "leads", "id": 3, "name": None, "extra": '[{"id":"1"},{"id":1},{"id":9}]'},
            {"kind": "leads", "id": 4, "name": "Sinov", "extra": None}]
    assert _match(rows, "sinov") == [4] and _match(rows, "1234") == []


@pytest.fixture
def panel(store, monkeypatch):  # noqa: F811
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from src.api import security
    from src.api.rbac import Principal, Role
    from src.api.crm.routes import parallel_crm as api

    who = [Principal("seller-a", Role.SELLER, "test")]
    monkeypatch.setattr(security, "authorize_connection", lambda request: who[0])
    monkeypatch.setenv("OISHA_CRM_SELLER_ENUM_MAP_JSON", '{"seller-a":5,"seller-b":6}')

    async def get_store():
        return store
    monkeypatch.setattr(api.runtime, "get_store", get_store)
    fill(store)
    app = FastAPI()
    app.include_router(api.router)
    return TestClient(app), who


def test_api_searches_all_pipelines_for_a_manager(panel):
    from src.api.rbac import Principal, Role
    client, who = panel
    who[0] = Principal("synthetic-owner", Role.OWNER, "session")
    board = client.get(PATH + "?pipeline=1").json()
    assert [row["id"] for row in board["leads"]] == [105, 104, 101] and board["searching"] is False
    result = client.post(PATH + "?pipeline=1", json={"q": " 1234 "}, headers=HEADERS).json()
    assert [row["id"] for row in result["leads"]] == [102, 101]
    assert result["searching"] is True and result["limit"] == 200
    assert result["cards"]["102"]["contact"] == "Gʻayrat Sinovov"
    blank = client.post(PATH + "?pipeline=1", json={"q": "  "}, headers=HEADERS).json()
    assert blank["searching"] is False and blank["loaded_total"] == 3


def test_seller_cannot_learn_that_another_sellers_client_exists(panel):
    client, _ = panel

    def ask(q):
        return client.post(PATH + "?pipeline=1", json={"q": q}, headers=HEADERS)
    assert [row["id"] for row in ask("1234").json()["leads"]] == [101]
    hidden, absent = ask("900007788"), ask("900009999")
    assert hidden.status_code == absent.status_code == 200
    assert hidden.json() == absent.json() and hidden.json()["loaded_total"] == 0


def test_search_text_stays_out_of_urls_and_logs(panel, caplog):
    client, _ = panel
    caplog.set_level(logging.DEBUG)
    assert client.get(PATH + "?q=synthetic").status_code == 400
    assert client.get(PATH + "?q=").status_code == 200
    caplog.clear()
    assert client.post(PATH, json={"q": "900007788"}, headers=HEADERS).status_code == 200
    assert "7788" not in caplog.text
    assert client.post(PATH, json={"q": "x"}).status_code == 403
    assert client.post(PATH, json={"q": "x" * 101}, headers=HEADERS).status_code == 422


CONSOLE = SETUP + BOOT + r"""
setImmediate(async()=>{
    const run=code=>vm.runInContext(code,context), find=id=>nodes.get(id), sent=[];
    const statuses=[{id:1,name:"Unsorted",type:1},{id:2,name:"First"},{id:4,name:"Second"},{id:142,name:"Won"},{id:143,name:"Lost"}];
    let searching=true, leads=[{id:1,name:"A",revision:"r",status_id:4,pipeline_id:3},{id:2,name:"B",status_id:143,pipeline_id:5}];
    context.fetch=async(path,options)=>{
        sent.push([path,options.method,options.body]);
        return {ok:true,json:async()=>({searching,writeback:true,can_write:true,account:{},users:[],operations:[],sync:{state:"ready"},
            pipelines:[3,5,7].map(id=>({id,name:"P"+id,_embedded:{statuses}})),leads,loaded_total:leads.length,limit:200,offset:0})};
    };
    const titles=()=>find("board").children.map(c=>c.children[0]?.children[0]?.textContent);
    find("pipeline").value="7";find("search").value=" 90 000 12 34 ";find("show-empty").checked=true;
    await run("load()");
    assert.equal(sent[0][1],"POST");
    assert.deepEqual(JSON.parse(sent[0][2]),{q:"90 000 12 34"});
    assert.ok(!sent[0][0].includes("000") && !sent[0][0].includes("q="));
    assert.deepEqual(titles(),["P3 / Second","P5 / Lost","P3 / First","P5 / First","P5 / Second"]);
    const closed=find("board").children[1].children[1];
    assert.ok(closed.children.some(x=>x.textContent==="Yopilgan bitim"));
    assert.match(find("board-scope").textContent,/barcha voronkalar/);

    // Boʻsh ustun qidiruvda ham kartani qabul qiladi.
    assert.equal(run("dragged=data.leads[0];var ok=dropAllowed({id:2,type:0,pipeline_id:3});dragged=null;ok"),true);
    find("show-empty").checked=false;run("renderBoard()");
    assert.deepEqual(titles(),["P3 / Second","P5 / Lost"]);

    leads=[];find("show-empty").checked=true;await run("load()");
    assert.match(find("board").children[0].textContent,/Bitim topilmadi/);
    run(`data={...data,unsorted:{total:1,checked_at:Date.now()/1000,items:[{uid:"u",name:"Ariza",source:"Test"}]}};renderBoard()`);
    assert.deepEqual(titles(),["Saralanmagan"]);

    searching=false;leads=[{id:3,name:"C",status_id:2,pipeline_id:3}];
    find("pipeline").value="3";find("pipeline").onchange();
    assert.equal(find("search").value,"");
    await new Promise(setImmediate);
    assert.equal(sent.at(-1)[1],undefined);
    assert.deepEqual(titles(),["First","Second"]);
});
process.on("unhandledRejection",e=>{throw e});
"""


def test_console_posts_the_search_and_shows_pipeline_and_stage():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node runtime unavailable")
    templates = Path(__file__).resolve().parents[1] / "src" / "api" / "crm" / "templates"
    subprocess.run([node, "-"], input=CONSOLE, text=True, encoding="utf8", cwd=templates, timeout=10, check=True)
