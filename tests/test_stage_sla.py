from datetime import datetime
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.services.core.crm import stage_sla as s

NOW = 1_765_270_800  # 2025-12-09 ~14:00 Tashkent
DAY = 86400


def lead(lid, status, price=0, seller=None, **extra):
    ld = {"id": lid, "name": f"L{lid}", "status_id": status, "pipeline_id": s.PIPELINE_ID, "price": price, "created_at": NOW - 100 * DAY}
    if seller:
        ld["custom_fields_values"] = [{"field_id": s.SELLER_FIELD_ID, "values": [{"value": seller}]}]
    ld.update(extra)
    return ld


def kinds(ld, age, tasks=()):
    return [x.kind for x in s.evaluate_lead(ld, NOW - age, list(tasks), NOW)]


def test_new_lead_15_min():
    assert kinds(lead(1, s.ST_NEW), 10 * 60) == []
    assert kinds(lead(1, s.ST_NEW), 20 * 60) == ["first_contact"]


def test_no_answer_3_days():
    assert kinds(lead(1, s.ST_NO_ANSWER), 2 * DAY) == []
    assert kinds(lead(1, s.ST_NO_ANSWER), 4 * DAY) == ["no_answer"]


def test_talk_task_then_escalate():
    assert kinds(lead(1, s.ST_TALK), int(3.5 * DAY)) == ["talk_task"]
    assert kinds(lead(1, s.ST_TALK), 5 * DAY) == ["talk_task", "talk_escalate"]


def test_meeting_date_passed():
    future = [{"complete_till": NOW + DAY}]
    past = [{"complete_till": NOW - DAY}]
    assert kinds(lead(1, s.ST_MEETING_AGREED), DAY, future) == []
    assert kinds(lead(1, s.ST_MEETING_AGREED), DAY, past) == ["meeting_overdue"]


def test_kp_and_proposal_and_zero_budget():
    assert kinds(lead(1, s.ST_MEETING_DONE), 2 * DAY) == ["kp_overdue"]
    assert kinds(lead(1, s.ST_PROPOSAL, price=5_000_000), 2 * DAY) == []
    assert kinds(lead(1, s.ST_PROPOSAL, price=0), 8 * DAY) == ["proposal_overdue", "zero_budget"]


def test_other_pipeline_ignored():
    assert kinds(lead(1, s.ST_NEW, pipeline_id=1), DAY) == []


def test_entered_map_uses_latest_event():
    m = s.entered_map_from_events([{"entity_id": 5, "created_at": 10}, {"entity_id": 5, "created_at": 20}])
    assert m == {5: 20}
    assert s.stage_entered_at({"id": 5, "created_at": 1}, m) == 20
    assert s.stage_entered_at({"id": 6, "created_at": 1}, m) == 1


def test_seller_from_field():
    assert s.seller_of(lead(1, s.ST_NEW, seller="Sigmon")) == "sigmona"
    assert s.seller_of(lead(1, s.ST_NEW, seller="Tetamura")) == "tetamura"


def test_stuck_report_groups_by_seller():
    leads = [lead(1, s.ST_TALK, seller="Tetamura"), lead(2, s.ST_TALK, seller="Tetamura"), lead(3, s.ST_TALK, seller="Tetamura")]
    by_lead = {2: [{"complete_till": NOW - DAY}], 3: [{"complete_till": NOW + DAY}]}
    rep = s.build_stuck_report(leads, by_lead, datetime.fromtimestamp(NOW), "jonbranding")
    assert list(rep) == ["tetamura"]
    assert "2 ta" in rep["tetamura"] and "leads/detail/1" in rep["tetamura"] and "leads/detail/3" not in rep["tetamura"]


@pytest.mark.asyncio
async def test_shadow_sends_nothing(monkeypatch):
    monkeypatch.setattr(s, "fetch_snapshot", AsyncMock(return_value=([lead(1, s.ST_NEW)], {1: NOW - DAY}, {})))
    bot = MagicMock(send_message=AsyncMock())
    amo = MagicMock(create_task=AsyncMock())
    res = await s.run_stage_sla(amo, MagicMock(), bot, datetime.fromtimestamp(NOW).replace(hour=10), mode="shadow")
    assert [x.kind for x in res["signals"]] == ["first_contact"]
    bot.send_message.assert_not_called()
    amo.create_task.assert_not_called()


@pytest.mark.asyncio
async def test_live_dedups_and_creates_talk_task(monkeypatch):
    monkeypatch.setattr(s, "fetch_snapshot", AsyncMock(return_value=([lead(1, s.ST_TALK, seller="Tetamura")], {1: NOW - 5 * DAY}, {})))
    monkeypatch.setattr(s, "_leader_chat", lambda: 42)
    seen = set()

    async def claim(key, day):
        if key in seen:
            return False
        seen.add(key)
        return True

    db = MagicMock(claim_job_run=claim, release_job_run=AsyncMock())
    bot = MagicMock(send_message=AsyncMock())
    amo = MagicMock(create_task=AsyncMock(return_value=True), subdomain="jonbranding")
    now = datetime.fromtimestamp(NOW).replace(hour=10)
    r1 = await s.run_stage_sla(amo, db, bot, now, mode="live")
    assert r1["tasks"] == 1 and r1["sent"] == 2  # rahbar signali + Tetamura hisoboti
    r2 = await s.run_stage_sla(amo, db, bot, now, mode="live")
    assert r2["tasks"] == 0 and r2["sent"] == 0


@pytest.mark.asyncio
async def test_quiet_hours_skip(monkeypatch):
    fetch = AsyncMock()
    monkeypatch.setattr(s, "fetch_snapshot", fetch)
    await s.run_stage_sla(MagicMock(), MagicMock(), MagicMock(), datetime.fromtimestamp(NOW).replace(hour=23), mode="live")
    fetch.assert_not_called()
