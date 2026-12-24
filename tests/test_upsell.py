"""Avtomatik upsell — in-memory SQLite va soxta amoCRM bilan."""
from __future__ import annotations

import asyncio
import sqlite3

from src.services.core.crm.amocrm_pipeline_config import (
    SALES_PIPELINE_ID,
    SALES_QUALIFICATION_STATUS_ID,
    STATUS_WON,
)
from src.services.core.leads import upsell
from src.services.core.leads.upsell import UpsellService, next_service

NOW = upsell.START_TS + 3600


class MemPool:
    def __init__(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row

    async def execute(self, query, params=None):
        return [dict(r) for r in self.conn.execute(query, params or []).fetchall()]

    async def commit(self):
        self.conn.commit()


class FakeAmo:
    def __init__(self, leads):
        self.leads = leads
        self.created, self.notes, self.tasks, self.responsible = [], [], [], []
        self.fail = False
        self.queries = []
        self.existing = []

    async def get_leads(self, **kw):
        self.queries.append(kw)
        if "query" in kw:
            return [{"id": i, "name": n} for i, n in self.existing]
        return self.leads if kw.get("page", 1) == 1 else []

    def create_lead_for_contact(self, **kw):
        self.created.append(kw)
        return None if self.fail else 900 + len(self.created)

    def update_lead_responsible(self, lead_id, user_id):
        self.responsible.append((lead_id, user_id))

    def add_lead_note(self, lead_id, text):
        self.notes.append((lead_id, text))
        return True

    async def create_task(self, element_id, text, complete_till, responsible_user_id=None):
        self.tasks.append((element_id, text, responsible_user_id))
        return True


def lead(services, lead_id=1, **extra):
    fields = [
        {"field_id": upsell.SERVICE_FIELD_ID, "field_name": "Xizmat",
         "values": [{"value": "x", "enum_id": s} for s in services]},
        {"field_id": 1034673, "field_name": "Faoliyat sohasi", "values": [{"value": "IT", "enum_id": 7}]},
        {"field_id": 1037937, "field_name": "Telegram @username", "values": [{"value": "@ali"}]},
        {"field_id": 1551701, "field_name": "Brend / Biznes nomi", "values": [{"value": "Aziya Les"}]},
        {"field_id": 1545969, "field_name": "Avans summasi (UZS)", "values": [{"value": "1000"}]},
    ]
    data = {
        "id": lead_id, "name": "Ravshanbek", "status_id": STATUS_WON,
        "pipeline_id": SALES_PIPELINE_ID, "closed_at": NOW, "responsible_user_id": 55,
        "custom_fields_values": fields,
        "_embedded": {"contacts": [{"id": 77, "is_main": True}]},
    }
    data.update(extra)
    return data


def run(svc):
    return asyncio.run(svc.run_once())


def test_mapping():
    assert next_service([upsell.NAMING_CHECK]) == upsell.PATENT
    assert next_service([upsell.NAMING]) == upsell.LOGO
    assert next_service([upsell.LOGO]) == upsell.BRANDBOOK
    assert next_service([upsell.NAMING, upsell.LOGO]) == upsell.BRANDBOOK
    assert next_service([upsell.LOGO, upsell.PATENT]) is None
    for big in upsell.BIG_SERVICES:
        assert next_service([big]) is None
    assert next_service([]) is None


def test_creates_new_lead_once():
    amo = FakeAmo([lead([upsell.NAMING_CHECK])])
    svc = UpsellService(amo, MemPool(), clock=lambda: NOW)
    assert run(svc)["created"] == 1
    assert run(svc)["created"] == 0  # idempotent
    assert len(amo.created) == 1
    kw = amo.created[0]
    assert kw["contact_id"] == 77
    assert kw["lead_name"] == "Aziya Les — Patentlash (davomi)"
    assert kw["pipeline_id"] == SALES_PIPELINE_ID
    assert kw["status_id"] == SALES_QUALIFICATION_STATUS_ID
    ids = {f["field_id"]: f["values"] for f in kw["custom_fields"]}
    assert ids[upsell.SERVICE_FIELD_ID] == [{"enum_id": upsell.PATENT}]
    assert ids[1034673] == [{"enum_id": 7}]
    assert ids[1037937] == [{"value": "@ali"}]
    assert 1545969 not in ids  # moliya maydoni koʻchmaydi
    assert amo.responsible == [(901, 55)]
    assert amo.tasks and amo.tasks[0][0] == 901 and amo.tasks[0][2] == 55
    assert {n[0] for n in amo.notes} == {1, 901}


def test_big_service_and_missing_contact_skip():
    leads = [lead([upsell.BRANDBOOK], 1), lead([upsell.LOGO], 2, _embedded={"contacts": []}), lead([], 3)]
    amo = FakeAmo(leads)
    stats = run(UpsellService(amo, MemPool(), clock=lambda: NOW))
    assert stats["created"] == 0 and stats["skipped"] == 3
    assert amo.created == []


def test_old_or_foreign_leads_skipped():
    leads = [lead([upsell.LOGO], 1, closed_at=upsell.START_TS - 10), lead([upsell.LOGO], 2, pipeline_id=1)]
    amo = FakeAmo(leads)
    assert run(UpsellService(amo, MemPool(), clock=lambda: NOW))["created"] == 0


LATER = NOW + upsell.RESERVATION_TTL_SECONDS + 1


def test_failed_create_retries_after_ttl():
    amo = FakeAmo([lead([upsell.NAMING])])
    pool = MemPool()
    amo.fail = True
    assert run(UpsellService(amo, pool, clock=lambda: NOW))["failed"] == 1
    amo.fail = False
    assert run(UpsellService(amo, pool, clock=lambda: NOW))["created"] == 0  # TTL kutiladi
    assert run(UpsellService(amo, pool, clock=lambda: LATER))["created"] == 1
    assert amo.created[-1]["lead_name"] == "Aziya Les — Logo (davomi)"


def test_uncertain_create_reconciled_not_duplicated():
    amo = FakeAmo([lead([upsell.NAMING])])
    pool = MemPool()
    amo.fail = True  # amoCRM bitimni ochdi, lekin javob yoʻqoldi
    run(UpsellService(amo, pool, clock=lambda: NOW))
    amo.fail = False
    amo.existing = [(555, "Aziya Les — Logo (davomi)")]
    run(UpsellService(amo, pool, clock=lambda: LATER))
    assert len(amo.created) == 1  # qayta ochilmadi
    run(UpsellService(amo, pool, clock=lambda: LATER + 10_000))
    assert len(amo.created) == 1


def test_interrupted_reservation_recovered():
    amo = FakeAmo([lead([upsell.LOGO])])
    pool = MemPool()
    svc = UpsellService(amo, pool, clock=lambda: NOW)
    asyncio.run(svc.init())
    asyncio.run(svc._reserve(1, upsell.BRANDBOOK))  # jarayon shu yerda toʻxtadi
    assert run(UpsellService(amo, pool, clock=lambda: LATER))["created"] == 1


def test_paginates():
    amo = FakeAmo([lead([upsell.LOGO], i) for i in range(1, upsell.PAGE_SIZE + 1)])
    stats = run(UpsellService(amo, MemPool(), clock=lambda: NOW))
    assert stats["created"] == upsell.PAGE_SIZE
    assert [q.get("page") for q in amo.queries if "query" not in q] == [1, 2]


def test_query_window_not_before_start():
    amo = FakeAmo([])
    run(UpsellService(amo, MemPool(), clock=lambda: NOW))
    q = amo.queries[0]
    assert q["status_id"] == STATUS_WON
    assert q["filter[statuses][0][pipeline_id]"] == SALES_PIPELINE_ID
    assert q["filter[closed_at][from]"] == upsell.START_TS
