"""Hunter yagona yozuvchisi — in-memory SQLite va soxta amoCRM bilan."""
from __future__ import annotations

import sqlite3
import time

import pytest

from src.services.core.crm.amocrm_pipeline_config import SALES_NEW_STATUS_ID, SALES_PIPELINE_ID, STATUS_WON
from src.services.core.leads import hunter
from src.services.core.leads.hunter import Candidate, HunterWriter, normalize_phone, normalize_username


class MemPool:
    def __init__(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row

    async def execute(self, query, params=None):
        return [dict(r) for r in self.conn.execute(query, params or []).fetchall()]

    async def commit(self):
        self.conn.commit()


class FakeAmo:
    def __init__(self):
        self.ensured, self.standalone, self.notes = [], [], []
        self.next_id = 500
        self.fail = False
        self.tags = []
        self.lead_status = {}
        self.note_ok = True
        self.active_by_phone = {}

    async def ensure_lead(self, **kw):
        self.ensured.append(kw)
        if self.fail:
            from src.services.core.crm.parallel.intake import rejected
            rejected(422)
            return None
        self.next_id += 1
        return self.next_id

    async def create_standalone_lead(self, **kw):
        self.standalone.append(kw)
        self.next_id += 1
        return self.next_id

    def add_lead_note(self, lead_id, text):
        self.notes.append((lead_id, text))
        if not self.note_ok:
            from src.services.core.crm.parallel.intake import rejected
            rejected(422, note=True)
        return {"ok": True} if self.note_ok else False

    def find_active_lead_by_phone(self, phone, pipeline_id=None):
        return self.active_by_phone.get(phone)

    async def add_lead_tag(self, lead_id, tag):
        self.tags.append((lead_id, tag))
        return True

    async def get_lead(self, lead_id):
        if lead_id in self.lead_status and self.lead_status[lead_id] is None:
            return None
        return {"id": lead_id, "status_id": self.lead_status.get(lead_id, SALES_NEW_STATUS_ID)}


@pytest.fixture(autouse=True)
def _no_lead_assignment(monkeypatch):
    # Biriktirish o'z testlarida; bu yerda haqiqiy guruhga xabar ketmasin.
    monkeypatch.setenv("LEAD_ASSIGNMENT_ENABLED", "0")


@pytest.fixture
def setup():
    amo, pool = FakeAmo(), MemPool()
    return amo, pool, HunterWriter(amo, pool)


def states(pool):
    return [r["state"] for r in pool.conn.execute("SELECT state FROM hunter_candidates ORDER BY id")]


@pytest.mark.parametrize(
    "raw,expected",
    [("90 123 45 67", "+998901234567"), ("+998 (90) 123-45-67", "+998901234567"),
     ("998901234567", "+998901234567"), ("1 2 3 4", None), ("Raqam yo'q", None), (None, None)],
)
def test_normalize_phone(raw, expected):
    assert normalize_phone(raw) == expected


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("@ali_dev", "ali_dev"),
        ("ali_dev", "ali_dev"),
        ("  @ALI_DEV  ", "ali_dev"),
        ("@ab", None),
        ("Username yo'q", None),
        ("Raqam yo'q", None),
        ("None", None),
        (None, None),
    ],
)
def test_normalize_username(raw, expected):
    assert normalize_username(raw) == expected


async def test_new_lead_goes_to_sales_new(setup):
    amo, pool, w = setup
    r = await w.submit(Candidate(source="site", name="Ali", phone="901234567", note="logo"))
    assert r.ok and r.state == "sent" and r.lead_id == 501
    assert amo.ensured[0]["pipeline_id"] == SALES_PIPELINE_ID
    assert amo.ensured[0]["status_id"] == SALES_NEW_STATUS_ID
    assert amo.ensured[0]["phone"] == "+998901234567"
    assert "site" in amo.ensured[0]["note"] and "logo" in amo.ensured[0]["note"]
    assert states(pool) == ["sent"]
    assert amo.tags == [(501, "hunter:site")]


async def test_same_phone_twice_adds_note_not_lead(setup):
    amo, pool, w = setup
    await w.submit(Candidate(source="site", name="Ali", phone="+998901234567"))
    r = await w.submit(Candidate(source="meta", name="Ali V", phone="90 123 45 67"))
    assert r.state == "duplicate" and r.lead_id == 501
    assert len(amo.ensured) == 1
    assert amo.notes[0][0] == 501 and "meta" in amo.notes[0][1]


async def test_no_phone_uses_username(setup):
    amo, pool, w = setup
    r1 = await w.submit(
        Candidate(
            source="site",
            name="Ali",
            phone="Raqam yo'q",
            username="@ali_dev",
            external_id="tg:7",
        )
    )
    r2 = await w.submit(
        Candidate(
            source="site",
            name="Ali",
            username="ali_dev",
            external_id="tg:7",
        )
    )
    assert r1.state == "sent" and r2.state == "duplicate"
    assert len(amo.standalone) == 1
    assert "hunter:site" in amo.standalone[0]["tags"]
    assert "tg:@ali_dev" in amo.standalone[0]["tags"]
    assert "Username: @ali_dev" in amo.standalone[0]["note"]


async def test_no_phone_and_no_username_rejected(setup):
    amo, pool, w = setup
    r = await w.submit(
        Candidate(
            source="site",
            name="Ali",
            phone="Raqam yo'q",
            username="Username yo'q",
            external_id="tg:7",
        )
    )
    assert not r.ok
    assert r.state == "failed"
    assert r.error == "no_contact_channel"
    assert amo.ensured == []
    assert amo.standalone == []
    assert states(pool) == ["failed"]


async def test_no_key_rejected(setup):
    amo, pool, w = setup
    r = await w.submit(Candidate(source="x", name="Ali"))
    assert not r.ok and r.error == "no_phone_or_external_id"
    assert amo.ensured == [] and amo.standalone == []


async def test_daily_limit_only_for_non_inbound(setup, monkeypatch):
    amo, pool, w = setup
    monkeypatch.setenv("HUNTER_DAILY_LIMIT", "2")
    for i in range(3):
        await w.submit(Candidate(source="channel", kind="signal", name=f"S{i}", phone=f"90000000{i}"))
    r = await w.submit(Candidate(source="site", name="Inbound", phone="901111111"))
    assert states(pool) == ["sent", "sent", "limited", "sent"]
    assert r.ok


def test_default_limit_is_20(monkeypatch):
    monkeypatch.delenv("HUNTER_DAILY_LIMIT", raising=False)
    assert hunter.daily_limit() == 20


async def test_amocrm_failure_stays_pending(setup):
    amo, pool, w = setup
    amo.fail = True
    r = await w.submit(Candidate(source="site", name="Ali", phone="901234567"))
    assert not r.ok and r.state == "pending"
    row = pool.conn.execute("SELECT state, attempts, error FROM hunter_candidates").fetchone()
    assert tuple(row) == ("pending", 1, "amocrm_rejected")
    amo.fail = False
    r2 = await w.submit(Candidate(source="site", name="Ali", phone="901234567"))
    assert r2.state == "sent"  # band qilingan kalit bo'shatilgan


async def test_in_flight_key_blocks_second_writer(setup):
    amo, pool, w = setup
    await w.init()
    assert await w._reserve(["phone:+998901234567"])
    r = await w.submit(Candidate(source="meta", name="Ali", phone="901234567"))
    assert r.state == "busy"
    assert amo.ensured == []


async def test_phone_learned_later_matches_telegram_identity(setup):
    amo, pool, w = setup
    r1 = await w.submit(Candidate(source="site", name="Ali", username="ali_dev", external_id="tg:7"))
    r2 = await w.submit(Candidate(source="site", name="Ali", phone="901234567", external_id="tg:7"))
    r3 = await w.submit(Candidate(source="meta", name="Ali", phone="+998901234567"))
    assert (r1.state, r2.state, r3.state) == ("sent", "duplicate", "duplicate")
    assert r1.lead_id == r2.lead_id == r3.lead_id
    assert amo.ensured == []


async def test_closed_lead_gets_new_deal(setup):
    amo, pool, w = setup
    r1 = await w.submit(Candidate(source="site", name="Ali", phone="901234567"))
    amo.lead_status[r1.lead_id] = STATUS_WON
    r2 = await w.submit(Candidate(source="site", name="Ali", phone="901234567"))
    assert r2.state == "sent" and r2.lead_id != r1.lead_id


async def test_unreadable_lead_stays_pending(setup):
    amo, pool, w = setup
    r1 = await w.submit(Candidate(source="site", name="Ali", phone="901234567"))
    amo.lead_status[r1.lead_id] = None
    r2 = await w.submit(Candidate(source="site", name="Ali", phone="901234567"))
    assert (r2.ok, r2.state, r2.error) == (False, "pending", "lead_check_failed")
    assert len(amo.ensured) == 1


async def test_failed_duplicate_note_is_not_success(setup):
    amo, pool, w = setup
    await w.submit(Candidate(source="site", name="Ali", phone="901234567"))
    amo.note_ok = False
    r = await w.submit(Candidate(source="meta", name="Ali", phone="901234567"))
    assert (r.ok, r.state, r.error) == (False, "pending", "note_failed")


async def test_group_sync_is_limited_signal(monkeypatch):
    from src.services.core.crm import crm_service

    amo, pool = FakeAmo(), MemPool()
    monkeypatch.setattr("src.database_pool.db_pool", pool)
    monkeypatch.setenv("HUNTER_DAILY_LIMIT", "0")
    svc = crm_service.CRMService.__new__(crm_service.CRMService)
    svc.amocrm = amo
    out = await svc.sync_lead(1, "G", "901234567", source="telegram_group_tn5", kind="signal")
    assert out["state"] == "limited" and amo.ensured == []


async def test_crm_service_routes_through_hunter(monkeypatch):
    from src.services.core.crm import crm_service

    amo, pool = FakeAmo(), MemPool()
    monkeypatch.setattr("src.database_pool.db_pool", pool)
    svc = crm_service.CRMService.__new__(crm_service.CRMService)
    svc.amocrm = amo
    out = await svc.sync_lead(
        42, "Ali", "+998901234567", note="sifatli", price=0, extra_fields={"x": 1}, source="site"
    )
    assert out == {"success": True, "lead_id": 501, "state": "sent"}
    assert amo.ensured[0]["status_id"] == SALES_NEW_STATUS_ID


async def test_active_lead_outside_hunter_gets_note_not_moved(setup):
    amo, pool, w = setup
    amo.active_by_phone["+998901234567"] = {"id": 33, "pipeline_id": 1}
    r = await w.submit(Candidate(source="meta_lead_ads", name="Ali", phone="901234567"))
    assert (r.state, r.lead_id) == ("duplicate", 33)
    assert amo.ensured == [] and amo.notes[0][0] == 33


async def test_custom_fields_passed_through(setup):
    amo, pool, w = setup
    cf = [{"field_id": 1, "values": [{"value": "x"}]}]
    await w.submit(Candidate(source="meta_lead_ads", name="A", phone="901234567", custom_fields=cf))
    await w.submit(Candidate(source="meta_lead_ads", name="B", username="b_lead", external_id="leadgen:9", custom_fields=cf))
    assert amo.ensured[0]["custom_fields"] == cf
    assert amo.standalone[0]["custom_fields"] == cf


def _age_rows(pool, seconds=3600):
    pool.conn.execute("UPDATE hunter_candidates SET changed_at = changed_at - ?", [seconds])


async def test_retry_sends_pending_with_original_data(setup, monkeypatch):
    monkeypatch.setattr(hunter, "is_quiet_hours", lambda: False)
    amo, pool, w = setup
    amo.fail = True
    cf = [{"field_id": 1, "values": [{"value": "x"}]}]
    await w.submit(Candidate(source="meta_lead_ads", name="Ali", phone="901234567",
                             external_id="leadgen:5", note="n", custom_fields=cf))
    amo.fail = False
    _age_rows(pool)
    stats = await w.retry_pending()
    assert stats == {"retried": 1, "sent": 1, "failed": 0}
    assert amo.ensured[-1]["custom_fields"] == cf and "n" in amo.ensured[-1]["note"]
    assert states(pool) == ["retried", "sent"]


async def test_retry_skips_recent_and_quiet_hours(setup, monkeypatch):
    amo, pool, w = setup
    amo.fail = True
    await w.submit(Candidate(source="site", name="Ali", phone="901234567"))
    monkeypatch.setattr(hunter, "is_quiet_hours", lambda: False)
    assert (await w.retry_pending())["retried"] == 0  # hali 10 daqiqa o'tmagan
    _age_rows(pool)
    monkeypatch.setattr(hunter, "is_quiet_hours", lambda: True)
    assert (await w.retry_pending())["retried"] == 0


async def test_retry_gives_up_after_max_attempts(setup, monkeypatch):
    monkeypatch.setattr(hunter, "is_quiet_hours", lambda: False)
    amo, pool, w = setup
    amo.fail = True
    await w.submit(Candidate(source="site", name="Ali", phone="901234567"))
    for _ in range(hunter.MAX_ATTEMPTS + 1):
        _age_rows(pool)
        await w.retry_pending()
    assert states(pool)[-1] == "failed"
    assert len(amo.ensured) == hunter.MAX_ATTEMPTS


async def test_failed_leads_notify_owner_once(setup, monkeypatch):
    from src.schedulers import hunter_retry_scheduler as sched

    monkeypatch.setattr(hunter, "is_quiet_hours", lambda: False)
    monkeypatch.setattr(sched, "is_quiet_hours", lambda: False)
    amo, pool, w = setup
    amo.fail = True
    await w.submit(Candidate(source="meta_lead_ads", name="<Ali>", phone="901234567"))
    for _ in range(hunter.MAX_ATTEMPTS + 1):
        _age_rows(pool)
        await w.retry_pending()
    sent = []
    monkeypatch.setattr(sched, "_send_owner", lambda text: sent.append(text) or False)
    assert await sched.notify_failures_once(w) == 0  # yuborilmadi -> keyingi safar qayta
    monkeypatch.setattr(sched, "_send_owner", lambda text: sent.append(text) or True)
    assert await sched.notify_failures_once(w) == 1
    assert await sched.notify_failures_once(w) == 0
    assert "&lt;Ali&gt;" in sent[-1] and "+998901234567" in sent[-1]
    assert "meta_lead_ads" in sent[-1]


async def test_no_owner_alert_in_quiet_hours(setup, monkeypatch):
    from src.schedulers import hunter_retry_scheduler as sched

    monkeypatch.setattr(sched, "is_quiet_hours", lambda: True)
    monkeypatch.setattr(sched, "_send_owner", lambda text: pytest.fail("sent in quiet hours"))
    assert await sched.notify_failures_once(setup[2]) == 0


def test_limit_report_summary():
    import importlib.util
    from pathlib import Path

    spec = importlib.util.spec_from_file_location(
        "hunter_limit_report", Path(__file__).resolve().parents[1] / "scripts" / "hunter_limit_report.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    day = 1_790_000_000
    leads = [
        {"created_at": day, "responsible_user_id": 1, "status_id": SALES_NEW_STATUS_ID},
        {"created_at": day + 60, "responsible_user_id": 1, "status_id": 1},
        {"created_at": day + 86400, "responsible_user_id": 2, "status_id": 1},
    ]
    text = mod.summarize(leads, 30)
    assert "jami 3 lid" in text and "maks 2" in text and "(33%)" in text


def _dm(**kw):
    return Candidate(source="telegram_dm", name="DM Lead: Ali", external_id="tg:7", **kw)


@pytest.mark.parametrize("contact", [{"phone": "901234567"}, {"username": "ali_dev"}, {}])
async def test_telegram_dm_never_creates_deal(setup, contact):
    amo, pool, w = setup
    r = await w.submit(_dm(**contact))
    assert (r.ok, r.state, r.lead_id) == (True, "skipped", None)
    assert amo.ensured == [] and amo.standalone == []
    assert states(pool) == ["skipped"]


@pytest.mark.parametrize("old_status", [None, STATUS_WON])
async def test_telegram_dm_deleted_or_closed_lead_moves_to_active_one(setup, old_status):
    amo, pool, w = setup
    await w.init()
    await w._bind(["ext:tg:7"], 100)
    amo.lead_status[100] = old_status
    assert (await w.submit(_dm(phone="901234567"))).state == "skipped"
    amo.active_by_phone["+998901234567"] = {"id": 200}
    r = await w.submit(_dm(phone="901234567"))
    assert (r.state, r.lead_id) == ("duplicate", 200)
    assert (await w.submit(_dm())).lead_id == 200  # kalit yangi bitimga o'tdi
    assert amo.ensured == [] and amo.standalone == []


async def test_instagram_reuses_only_sales_pipeline_lead(setup):
    """IG lidi loyiha bitimiga emas, faqat Sotuvdagi aktiv bitimga qoʻshiladi."""
    amo, pool, writer = setup
    seen = []

    def find(phone, pipeline_id=None):
        seen.append(pipeline_id)
        return None  # Sotuvda aktiv bitim yoʻq (loyiha bitimi filtrlanadi)

    amo.find_active_lead_by_phone = find
    result = await writer.submit(Candidate(
        source=hunter.INSTAGRAM, name="Ali", phone="+998901234567", external_id="ig:1"))
    assert result.state == hunter.SENT
    assert seen == [SALES_PIPELINE_ID]
    assert amo.ensured[0]["reuse_pipeline_id"] == SALES_PIPELINE_ID
    assert amo.ensured[0]["name"] == "Ali"


async def test_instagram_lead_is_not_auto_assigned(setup, monkeypatch):
    amo, pool, writer = setup
    called = []

    async def fake_assign(*a):
        called.append(a)

    monkeypatch.setattr(writer, "_assign", fake_assign)
    await writer.submit(Candidate(source=hunter.INSTAGRAM, name="Ali", phone="+998901234568"))
    await writer.submit(Candidate(source="meta_lead_ads", name="Vali", phone="+998901234569"))
    assert [a[2] for a in called] == ["meta_lead_ads"]


async def test_other_sources_keep_unfiltered_reuse(setup):
    amo, pool, writer = setup
    await writer.submit(Candidate(source="meta_lead_ads", name="Vali", phone="+998900009006"))
    assert "reuse_pipeline_id" not in amo.ensured[0]


def test_find_active_lead_by_phone_filters_pipeline():
    from src.services.core.crm.amocrm.contacts import AmoCRMContactsMixin

    obj = AmoCRMContactsMixin.__new__(AmoCRMContactsMixin)
    obj.get_contact_by_phone = lambda phone: {"id": 7}
    obj.get_active_leads_for_contact = lambda cid: [
        {"id": 1, "pipeline_id": 999, "updated_at": 20},
        {"id": 2, "pipeline_id": SALES_PIPELINE_ID, "updated_at": 10},
    ]
    assert obj.find_active_lead_by_phone("+998901234567")["id"] == 1
    assert obj.find_active_lead_by_phone("+998901234567", SALES_PIPELINE_ID)["id"] == 2
    assert obj.find_active_lead_by_phone("+998901234567", 12345) is None


@pytest.mark.asyncio
async def test_meta_replay_waits_for_pending_worker(setup, monkeypatch):
    amo, pool, writer = setup
    monkeypatch.setattr(hunter, "is_quiet_hours", lambda: False)
    candidate = Candidate(source="meta_lead_ads", name="Synthetic", phone="901234567",
                          external_id="leadgen:101", custom_fields=[{"field_id": 123}])
    amo.fail = True
    initial = await writer.submit(candidate)
    assert initial.state == hunter.PENDING
    assert await writer.submit(candidate) == initial
    assert len(amo.ensured) == 1
    assert len(await pool.execute("SELECT id FROM hunter_candidates")) == 1
    await pool.execute("UPDATE hunter_candidates SET changed_at=0")
    amo.fail = False
    assert (await writer.retry_pending())["sent"] == 1
    assert len(amo.ensured) == 2
    replay = await writer.submit(candidate)
    assert replay.ok and replay.replayed and replay.state == hunter.SENT
    assert replay.lead_id and not amo.notes and len(amo.ensured) == 2


@pytest.mark.asyncio
async def test_meta_no_channel_replay_accepts_correction_and_distinct_id(setup):
    from dataclasses import replace

    amo, pool, writer = setup
    bad = Candidate(source="meta_lead_ads", name="Synthetic", external_id="leadgen:102")
    assert (await writer.submit(bad)).state == hunter.FAILED
    assert (await writer.submit(bad)).state == hunter.FAILED
    assert (await writer.submit(replace(bad, external_id="leadgen:103"))).state == hunter.FAILED
    assert len(await pool.execute("SELECT id FROM hunter_candidates")) == 2
    assert (await writer.submit(replace(bad, phone="901234567"))).ok
    assert len(amo.ensured) == 1


@pytest.mark.asyncio
async def test_meta_old_chains_do_not_bypass_delay_or_replay_success(setup, monkeypatch):
    amo, pool, writer = setup
    monkeypatch.setattr(hunter, "is_quiet_hours", lambda: False)
    candidate = Candidate(source="meta_lead_ads", name="Synthetic", phone="901234567",
                          external_id="leadgen:104")
    amo.fail = True
    await writer.submit(candidate)
    await pool.execute("UPDATE hunter_candidates SET changed_at=0")
    # Seed a historical overlapping pending row directly. New submissions now replay it.
    await writer._log(candidate, hunter.identity_keys(candidate)[0], candidate.name,
                      normalize_phone(candidate.phone), hunter.PENDING, None,
                      "amocrm_rejected", "2026-12-20")
    assert (await writer.retry_pending())["retried"] == 0
    await pool.execute("UPDATE hunter_candidates SET changed_at=0")
    amo.fail = False
    assert (await writer.retry_pending(limit=1))["sent"] == 1
    assert (await writer.retry_pending())["retried"] == 0
    assert not amo.notes


@pytest.mark.asyncio
async def test_meta_claim_rechecks_event_and_keeps_separate_ids(setup, monkeypatch):
    from dataclasses import replace
    from src.services.core.leads.meta_replay import claim_retry

    amo, pool, writer = setup
    monkeypatch.setattr(hunter, "is_quiet_hours", lambda: False)
    candidate = Candidate(source="meta_lead_ads", name="Synthetic", phone="901234567",
                          external_id="leadgen:105")
    amo.fail = True
    await writer.submit(candidate)
    await writer._submit(candidate, attempts=hunter.MAX_ATTEMPTS)
    await writer.submit(replace(candidate, external_id="leadgen:106"))
    await pool.execute("UPDATE hunter_candidates SET changed_at=0")
    assert not await claim_retry(writer, 1, "retried")
    assert await writer.retry_pending() == {"retried": 1, "sent": 0, "failed": 1}
    assert not await claim_retry(writer, 3, "retried")
    assert (await writer.retry_pending())["retried"] == 0
    assert await pool.execute("SELECT attempts FROM hunter_candidates WHERE id=4") == [{"attempts": 2}]


@pytest.mark.asyncio
async def test_meta_success_replay_does_not_repeat_notes_or_hide_corrections(setup):
    from dataclasses import replace

    amo, pool, writer = setup
    first = Candidate(source="meta_lead_ads", name="Synthetic", phone="901234567",
                      external_id="leadgen:107", note="Synthetic first")
    created = await writer.submit(first)
    second = replace(first, external_id="leadgen:108")
    linked = await writer.submit(second)
    assert linked.state == hunter.DUPLICATE and not linked.replayed
    replay = await writer.submit(second)
    assert replay.replayed and replay.lead_id == created.lead_id
    assert replay.state == hunter.DUPLICATE and len(amo.notes) == 1
    corrected = await writer.submit(replace(second, note="Synthetic correction"))
    assert corrected.ok and not corrected.replayed and len(amo.notes) == 2
    assert len(await pool.execute("SELECT id FROM hunter_candidates")) == 3


@pytest.mark.asyncio
async def test_exhausted_meta_delivery_waits_for_exact_intake_review(setup, monkeypatch):
    from unittest.mock import AsyncMock
    from src.services.core.crm.parallel import intake
    from src.services.core.crm.parallel.store import Store

    amo, pool, writer = setup
    store = Store(pool)
    await store.init()
    monkeypatch.setattr(intake.runtime, "writable", lambda: True)
    monkeypatch.setattr(intake.runtime, "get_store", AsyncMock(return_value=store))
    monkeypatch.setattr(intake.runtime, "wake", lambda: None)
    monkeypatch.setattr(hunter, "is_quiet_hours", lambda: False)
    candidate = Candidate(source="meta_lead_ads", name="Synthetic", phone="901234567",
                          external_id="leadgen:109", custom_fields=[{"field_id": 1}])
    payload = dict(name=candidate.name, phone="+998901234567", price=0,
                   pipeline_id=SALES_PIPELINE_ID, status_id=SALES_NEW_STATUS_ID,
                   custom_fields=candidate.custom_fields)
    await intake.accept(None, payload, AsyncMock(return_value=None))
    amo.fail = True
    await writer.submit(candidate)
    await pool.execute("UPDATE hunter_candidates SET changed_at=0, attempts=?", [hunter.MAX_ATTEMPTS])
    assert (await writer.retry_pending())["failed"] == 1
    assert (await writer.submit(candidate)).state == hunter.FAILED
    assert states(pool) == [hunter.FAILED] and len(amo.ensured) == 1
    assert not await intake.unresolved(dict(payload, name="Different"))
    assert not await intake.unresolved(dict(payload, custom_fields=None))
    await pool.execute("UPDATE parallel_crm_intake SET state='rejected'")
    amo.fail = False
    assert (await writer.submit(candidate)).ok
    assert len(amo.ensured) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("multiple", ["contacts", "deals"])
async def test_meta_shared_phone_waits_for_review_before_known_lead_or_retry(setup, monkeypatch, multiple):
    from unittest.mock import AsyncMock
    from src.services.core.crm.parallel import runtime
    from src.services.core.crm.parallel.store import Store
    from src.services.core.crm.parallel.intake import meta_receipts

    amo, pool, writer = setup
    store = Store(pool)
    await store.init()
    now = int(time.time())
    await store.set_metadata({"sync": {"state": "ready"}, "checked_contacts": now, "cursor_contacts": now,
                              "checked_leads": now, "cursor_leads": now})
    monkeypatch.setattr(runtime, "enabled", lambda: True)
    monkeypatch.setattr(runtime, "get_store", AsyncMock(return_value=store))
    monkeypatch.setattr(hunter, "is_quiet_hours", lambda: False)
    candidate = Candidate(source="meta_lead_ads", name="Synthetic", phone="901234567",
                          external_id="leadgen:110")
    contact = {"id": 1, "custom_fields_values": [
        {"field_code": "PHONE", "values": [{"value": "+998901234567"}]}]}
    await store.upsert("contacts", contact, 1)
    if multiple == "deals":
        amo.fail = True
        await writer.submit(candidate)
        await pool.execute("UPDATE hunter_candidates SET changed_at=0")
        for key in (1, 2):
            await store.upsert("leads", {"id": key, "status_id": 10,
                                       "_embedded": {"contacts": [{"id": 1}]}}, 2)
        amo.fail = False
        assert (await writer.retry_pending())["sent"] == 0
    else:
        await writer.init()
        await writer._bind(hunter.identity_keys(candidate), 501)
        await store.upsert("contacts", dict(contact, id=2), 2)
    result = await writer.submit(candidate)
    assert result.state == "review" and result.lead_id is None
    assert result.error == "ambiguous_phone"
    assert await writer.submit(candidate) == result
    assert states(pool).count("review") == 1
    assert (await meta_receipts(store))["items"][0]["reason"] == "ambiguous"
    assert not amo.notes and len(amo.ensured) == int(multiple == "deals")
    await store.upsert("leads" if multiple == "deals" else "contacts", {"id": 2, "is_deleted": True}, 3)
    assert (await writer.submit(candidate)).ok


@pytest.mark.asyncio
async def test_meta_overlap_lookup_failure_defers_write(setup, monkeypatch):
    from unittest.mock import AsyncMock
    from src.services.core.crm.parallel import runtime

    amo, pool, writer = setup
    monkeypatch.setattr(runtime, "enabled", lambda: True)
    monkeypatch.setattr(runtime, "get_store", AsyncMock(side_effect=TimeoutError))
    candidate = Candidate(source="meta_lead_ads", name="Synthetic", phone="901234567",
                          external_id="leadgen:111")
    result = await writer.submit(candidate)
    assert result.state == hunter.PENDING and result.error == "phone_check_failed"
    assert await writer.submit(candidate) == result
    assert states(pool) == [hunter.PENDING] and not amo.ensured and not amo.notes
