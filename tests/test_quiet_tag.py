"""«Tinch qoʻyilsin» belgili mijoz haqida Oisha hech kimga eslatmaydi."""
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.services.call_analytics import stale_leads as st
from src.services.core.crm import stage_sla as sla
from src.services.core.crm.amocrm import leads_query
from src.services.core.crm.auditor.classifier import ClassifierMixin
from src.services.core.crm.crm_guard import CRMGuard
from src.services.core.crm.crm_night_shift import CRMNightShift
from src.services.core.crm.enrichment.enricher import AmoCRMLeadEnricher
from src.services.core.crm.quiet_tag import QUIET_TAG, is_quiet_lead
from src.services.reporter.efficiency import EfficiencyMixin
from tests.test_seller_ownership import DAY, T, lead


def tagged(ld, *names):
    embedded = {**(ld.get("_embedded") or {}), "tags": [{"name": n} for n in names]}
    return {**ld, "_embedded": embedded}


@pytest.mark.parametrize("name", [
    QUIET_TAG, "Tinch qo'yilsin", "tinch qo’yilsin", "TINCH QO`YILSIN", "Tinch  qo‘yilsin ", "Tinch qöyilsin",
])
def test_tag_matches_any_apostrophe_and_case(name):
    assert is_quiet_lead(tagged({"id": 1}, "Mijoz", name))


@pytest.mark.parametrize("ld", [
    {"id": 1}, {"id": 1, "_embedded": None}, {"id": 1, "_embedded": {"tags": None}},
    tagged({"id": 1}, "Mijoz", "Iliq"), tagged({"id": 1}, "Tinch"), {"id": 1, "name": "Tinch qo'yilsin"},
])
def test_other_leads_are_not_quiet(ld):
    assert not is_quiet_lead(ld)


def test_stale_plan_neither_reminds_nor_offers_quiet_lead():
    reminded = {"entity_id": 2, "created_at": T - DAY, "params": {"text": f"{st.REMIND_PREFIX}: x"}}
    leads = [tagged(lead(1, "Tetamura"), QUIET_TAG), tagged(lead(2, "Tetamura"), QUIET_TAG), lead(3, "Tetamura")]
    p = st.plan(leads, [], [reminded], T)
    assert p.remind == {"tetamura": [(3, "L3")]}
    assert p.offer == [] and p.waiting == 0


def test_stage_sla_skips_quiet_lead_in_signals_and_stuck_report():
    base = {"name": "L", "status_id": sla.ST_PROPOSAL, "pipeline_id": sla.PIPELINE_ID, "price": 0, "created_at": T - 100 * DAY}
    quiet, usual = tagged({**base, "id": 1}, QUIET_TAG), {**base, "id": 2}
    assert {s.lead_id for s in sla.evaluate([quiet, usual], {}, {}, T)} == {2}
    assert [ld["id"] for ld, _ in sla.stuck_leads([quiet, usual], {}, T)] == [2]


def test_stagnated_leads_skip_quiet(monkeypatch):
    old = int(time.time()) - 3 * DAY
    rows = [tagged({"id": 1, "status_id": 5, "updated_at": old}, QUIET_TAG), {"id": 2, "status_id": 5, "updated_at": old}]
    resp = SimpleNamespace(status_code=200, json=lambda: {"_embedded": {"leads": rows}})
    monkeypatch.setattr(leads_query.requests, "get", lambda *a, **k: resp)
    amo = SimpleNamespace(_load_token=lambda: None, base_url="https://x", _get_headers=lambda: {}, last_error=None)
    owner = next(c for c in vars(leads_query).values() if isinstance(c, type) and hasattr(c, "check_stagnated_leads"))
    assert [ld["id"] for ld in owner.check_stagnated_leads(amo, hours=24)] == [2]


@pytest.mark.asyncio
async def test_card_analyser_leaves_quiet_lead_alone():
    """Tahlil yangi vazifa, izoh va mijozga javob qoralamasi yozadi: belgili kartada hech biri kerak emas."""
    class Auditor(ClassifierMixin):
        async def is_lead_audited(self, lead_id):
            raise AssertionError("belgili lid tahlilga oʻtmasligi kerak")

    quiet = tagged({"id": 1}, QUIET_TAG)
    assert await Auditor().audit_lead_by_data(quiet) == "skipped"
    assert await Auditor().audit_lead_by_data(quiet, force=True) == "skipped"
    with pytest.raises(AssertionError):
        await Auditor().audit_lead_by_data({"id": 2})


@pytest.mark.asyncio
async def test_enricher_writes_no_note_on_quiet_lead():
    amo = SimpleNamespace(add_lead_note=AsyncMock())
    enricher = AmoCRMLeadEnricher(amocrm=amo, db=None, user_client=None)
    res = await enricher.enrich_lead(1, tagged({"id": 1}, QUIET_TAG), phone="+998901112233", force=True)
    assert (res.status, res.reason) == ("skipped", "quiet_tag")
    amo.add_lead_note.assert_not_awaited()


@pytest.mark.asyncio
async def test_group_stagnant_alert_omits_quiet_lead():
    quiet, usual = tagged({"id": 1, "name": "Tinch"}, QUIET_TAG), {"id": 2, "name": "Oddiy"}
    reporter = EfficiencyMixin()
    reporter.crm = SimpleNamespace(amocrm=SimpleNamespace(get_leads_detailed=AsyncMock(return_value=[quiet, usual])))
    text = await reporter.get_stagnant_leads_alert()
    assert "Oddiy" in text and "Tinch" not in text
    reporter.crm.amocrm.get_leads_detailed.return_value = [quiet]
    assert await reporter.get_stagnant_leads_alert() == ""


@pytest.mark.asyncio
async def test_discipline_guard_does_not_see_quiet_lead(monkeypatch):
    resp = SimpleNamespace(status_code=200, json=lambda: {"_embedded": {"leads": [tagged({"id": 1}, QUIET_TAG), {"id": 2}]}})
    monkeypatch.setattr("requests.get", lambda *a, **k: resp)
    guard = CRMGuard.__new__(CRMGuard)
    guard.amo = SimpleNamespace(base_url="https://x", _get_headers=lambda: {})
    assert [ld["id"] for ld in await guard._get_active_leads(1)] == [2]


@pytest.mark.asyncio
async def test_night_shift_opens_no_task_on_quiet_lead():
    old = int(time.time()) - 10 * DAY
    base = {"status_id": 5, "updated_at": old, "responsible_user_id": 7}
    amo = SimpleNamespace(
        get_leads_detailed=AsyncMock(return_value=[tagged({**base, "id": 1}, QUIET_TAG), {**base, "id": 2}]),
        add_lead_tag=AsyncMock(), create_task=AsyncMock())
    shift = CRMNightShift.__new__(CRMNightShift)
    shift.amocrm = amo
    assert await shift.flag_stagnated_leads() == 1
    assert [c.kwargs["element_id"] for c in amo.create_task.await_args_list] == [2]
