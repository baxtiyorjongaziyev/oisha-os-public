"""Synthetic cases only, local CRM and Telegram renderers."""
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from src.services.core import academy_coach as coach
from src.services.core.academy_program import lesson, released_day
from src.services.core.crm.auditor.audit_actions import _coached_task
from src.services.core.crm.task_notifier.digest import format_task_digest
from src.services.core.sales_coach_reply import coach_reply

LEAD = {"pipeline_id": 11162698, "status_id": 87609522, "id": 12}
NOW = datetime(2026, 12, 29, 5, tzinfo=timezone.utc)


def test_release_local_boundaries_and_all_lessons():
    for stamp, expected in (("2026-12-27T03:59:59", 0), ("2026-12-27T04:00", 1),
                            ("2026-12-29T04:00", 3), ("2027-01-03T04:00", 8),
                            ("2027-02-28T04:00", 64), ("2027-05-01T00:00", 64)):
        assert released_day(datetime.fromisoformat(stamp + "+00:00")) == expected
    items = [lesson(i) for i in range(1, 65)]
    assert len({x.question for x in items}) == len({x.exercise for x in items}) == 64
    assert {x.correct for x in items} == {1, 2, 3}
    assert all(len(set(x.choices)) == 3 and x.why for x in items)
    for day in (0, -1, 65, True):
        with pytest.raises(ValueError):
            lesson(day)


def test_approved_stages_and_hidden_references(monkeypatch):
    monkeypatch.setattr(coach, "released_day", lambda: 0)
    for pipeline, stages in coach._STEPS.items():
        for status in stages:
            item = coach.crm_hint({"pipeline_id": pipeline, "status_id": status}, "Sintetik")
            assert item.startswith("Amaliyot · ") and len(item) <= 155
            assert "#PS_" not in item
    monkeypatch.setattr(coach, "released_day", lambda: 64)
    assert "#PS_47" in coach.crm_hint(LEAD, "Logo qimmat")
    assert "tekshiruv" in coach.crm_hint(LEAD, "Patent")
    assert "#PS_27" in coach.crm_hint(LEAD, "Qadoq")
    assert "rozilik" in coach.crm_hint({"pipeline_id": 10947042, "status_id": 86076846}, "Tarix")


@pytest.mark.parametrize("overrides", [
    {"status_id": 142}, {"status_id": 143}, {"pipeline_id": 10963570}, {"status_id": None},
    {"closed_at": 1}, {"is_deleted": True}, {"do_not_contact": True},
    {"_embedded": {"tags": [{"name": "Tinch qoʻyilsin"}]}},
])
def test_no_advice_on_ineligible(overrides):
    assert not coach.crm_hint(LEAD | overrides, "Logo")
    assert not coach.crm_hint(LEAD, "Qayta yozmang")
    assert not coach.crm_hint(LEAD, "Qimmat", summary="Не звонить")


def test_real_renderers_do_not_echo_summary(monkeypatch):
    monkeypatch.setattr(coach, "released_day", lambda: 64)
    action = "Qimmat ekan"
    text = _coached_task(LEAD, action, "Mijoz", "SYNTHETIC_ONLY")
    assert "SYNTHETIC_ONLY" not in text and "#PS_47" in text
    task = {"entity_id": 12, "complete_till": NOW.timestamp(), "text": text}
    content = format_task_digest([], [(task, LEAD)], NOW)
    assert content.count(action) == content.count("Amaliyot · ") == 1
    assert "SYNTHETIC_ONLY" not in content and "#PS_47" in content
    monkeypatch.setattr(coach, "is_private_contact", lambda **kwargs: True)
    assert not coach.crm_hint(LEAD, action)
    monkeypatch.setattr(coach, "is_private_contact", lambda **kw: kw.get("contact_id") == 99)
    contacts = {"contacts": [{"id": 99}]}
    assert not coach.crm_hint(LEAD | contacts, action)
    assert not coach.crm_hint(LEAD | {"_embedded": contacts}, action)


def test_weekly_thresholds_and_rotation(monkeypatch):
    monkeypatch.setattr(coach, "released_day", lambda: 64)
    d = SimpleNamespace(has_diagnosis=True, growth_stage="etirozlar")
    assert coach.weekly_review("report", [d]) == "report"
    assert "Jamoa mashqi" in coach.weekly_review("report", [d, d])
    assert "/academy" in coach.weekly_card("card", d, NOW)
    assert len({coach.stage_drill("etirozlar", i) for i in range(13)}) == 13
    assert not coach.stage_drill("unmeasured")
    d.has_diagnosis = False
    assert coach.weekly_card("card", d, NOW) == "card"
    assert coach.weekly_review("report", [d, d]) == "report"


@pytest.mark.asyncio
async def test_staff_fallback_without_owner_or_customer_data():
    async def blank(*args, **kwargs):
        return ""

    result = await coach_reply("Synthetic", "Nomaʼlum qimmat dedi", "", generate=blank)
    assert result == lesson(47).exercise
    assert "Nomaʼlum" not in result
    assert result != await coach_reply("Synthetic", "qimmat", "", generate=blank, is_owner=True)
    assert coach.reply_drill("ўйлаб кўраман") == lesson(44).exercise
    assert coach.reply_drill("oldindan toʻlov") == lesson(50).exercise
    assert not coach.reply_drill("Kun yaxshi oʻtdi")
