import asyncio
import json
import sqlite3

from src.services.core.knowledge import source_amocrm
from src.services.core.knowledge.extractor import extract_facts, parse_facts
from src.services.core.knowledge.models import contains_secret, fact_from_llm
from src.services.core.knowledge.runner import run_amocrm_ingest
from src.services.core.knowledge.store import KnowledgeStore


class FakeDB:
    def __init__(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row

    async def execute(self, sql, params=None):
        return self.conn.execute(sql, params or []).fetchall()

    async def commit(self):
        self.conn.commit()


def _item(**kw):
    base = {"entity_type": "client", "entity_id": "amocrm_lead:1", "fact_key": "need",
            "fact_value": "Logotip kerak", "confidence": 0.7, "domain": "marketing"}
    base.update(kw)
    return base


def run(coro):
    return asyncio.run(coro)


def test_secret_detection_and_rejection():
    assert contains_secret("parol: 1234")
    assert contains_secret("4111 1111 1111 1111")
    assert not contains_secret("Mijoz logotip xohlaydi")
    assert fact_from_llm(_item(fact_value="token abc"), "s", "r") is None


def test_finance_and_hr_forced_secret():
    f = fact_from_llm(_item(domain="finance", sensitivity="public"), "s", "r")
    assert f.sensitivity == "secret" and f.domain == "finance"
    t = fact_from_llm(_item(entity_type="team", entity_id="team:x"), "s", "r")
    assert t.sensitivity == "secret"
    assert fact_from_llm(_item(domain="weird"), "s", "r").domain == "general"


def test_parse_facts_handles_noise():
    raw = "Mana:\n" + json.dumps([_item(), {"bad": 1}]) + "\nrahmat"
    facts = parse_facts(raw, "amocrm", "amocrm_lead:1")
    assert len(facts) == 1 and facts[0].source_ref == "amocrm_lead:1"
    assert parse_facts("not json", "a", "b") == []


def test_store_confirm_conflict_and_visibility():
    store = KnowledgeStore(FakeDB())
    run(store.ensure_schema())
    f = fact_from_llm(_item(), "amocrm", "amocrm_lead:1")
    assert run(store.upsert(f)) == "inserted"
    assert run(store.upsert(f)) == "confirmed"
    ctx = run(store.get_entity_context("amocrm_lead:1"))
    assert ctx[0]["status"] == "confirmed" and ctx[0]["confidence"] > 0.7

    secret = fact_from_llm(_item(fact_key="budget", fact_value="10 mln", domain="finance"), "a", "r")
    run(store.upsert(secret))
    assert all(i["fact_key"] != "budget" for i in run(store.get_entity_context("amocrm_lead:1")))
    assert any(i["fact_key"] == "budget" for i in run(store.get_entity_context("amocrm_lead:1", "owner")))

    other = fact_from_llm(_item(fact_value="Sayt kerak"), "amocrm", "amocrm_lead:1")
    assert run(store.upsert(other)) == "conflict"
    assert len(run(store.list_conflicts())) == 2
    assert all(i["fact_key"] != "need" for i in run(store.get_entity_context("amocrm_lead:1", "owner")))


def test_extractor_strips_secret_lines_before_llm():
    seen = {}

    async def llm(prompt, system):
        seen["prompt"] = prompt
        return json.dumps([_item()])

    text = "Mijoz logotip va brendbuk xohlaydi\nparol: qwerty123"
    facts = run(extract_facts(text, "amocrm", "amocrm_lead:1", llm=llm))
    assert len(facts) == 1 and "qwerty" not in seen["prompt"]


class FakeAmo:
    def __init__(self):
        self.calls = []

    async def get_leads(self, **kw):
        self.calls.append(kw)
        return [{"id": 7, "name": "Kafe brending", "price": 5000, "updated_at": 100,
                 "custom_fields_values": [{"field_name": "Sotuvchi", "values": [{"value": "Tetamura"}]}]}]

    async def get_lead_notes(self, lead_id):
        return [{"params": {"text": "Mijoz Instagram uchun dizayn soʻradi"}}]


def test_amocrm_ingest_incremental():
    store = KnowledgeStore(FakeDB())
    amo = FakeAmo()

    async def llm(prompt, system):
        assert "Kafe brending" in prompt and "Tetamura" in prompt
        return json.dumps([_item(entity_id="amocrm_lead:7")])

    stats = run(run_amocrm_ingest(store, amo, llm=llm))
    assert stats == {"docs": 1, "inserted": 1, "confirmed": 0, "conflict": 0}
    assert run(store.get_cursor("amocrm")) == "101"
    run(run_amocrm_ingest(store, amo, llm=llm))
    assert amo.calls[-1]["filter[updated_at][from]"] == 101


def test_lead_to_text_skips_empty_notes():
    text = source_amocrm.lead_to_text({"id": 1, "name": "X"}, [{"params": {}}])
    assert text == "Lead #1: X"
