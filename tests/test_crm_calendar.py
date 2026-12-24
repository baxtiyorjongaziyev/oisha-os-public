"""Synthetic calendar boundaries independent of host timezone."""
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from src.services.core.crm.daily_report import models


def test_tashkent_report_uses_local_midnight(monkeypatch):
    zone = ZoneInfo("Asia/Tashkent")
    monkeypatch.setattr(models, "get_local_timezone", lambda: zone)
    monkeypatch.setattr(models, "get_local_now", lambda: datetime(2027, 1, 1, 0, 10, tzinfo=zone))
    start, end = models._ts_today()
    assert datetime.fromtimestamp(start, timezone.utc) == datetime(2026, 12, 31, 19, tzinfo=timezone.utc)
    assert end - start == 86399
    assert models._ts_yesterday()[1] == start - 1
    assert models.report_bounds(date(2026, 12, 31), date(2027, 1, 1)) == (start - 86400, end)


def test_daily_report_uses_selected_day_and_snapshot(monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock, Mock
    from src.services.core.crm.daily_report.fetcher import AmoFetcherMixin
    from src.services.core.crm.parallel import reports

    target = date(2026, 12, 18)
    # Synthetic budgets in whole UZS.
    leads = [{"status_id": 142, "price": 1234567}, {"status_id": 1, "price": 8765432}]
    snapshot = AsyncMock(return_value=(leads, leads, [], [], [], [], [], [], [], {}))
    monkeypatch.setattr(reports, "period_snapshot", snapshot)
    client = AmoFetcherMixin()
    client.WON_STATUS, client.LOST_STATUS = 142, 143
    client._calc_avg_response = AsyncMock(return_value=0)
    client._save_stats = Mock()
    stats = asyncio.run(client.fetch_stats(target))
    snapshot.assert_awaited_once_with(*models.report_bounds(target, target))
    assert stats.date_label == target.strftime("%b %d, %Y")
    client._save_stats.assert_called_once_with(target, stats)
    from src.services.core.crm.daily_report.formatter import FormatMixin
    assert stats.contacted is None and stats.qualified is None
    assert stats.open_new == 1 and stats.won == 1 and stats.lost == 0
    assert stats.revenue == 1234567 and stats.pipeline_value == 8765432
    old = models.CRMStats.from_dict({"revenue": 123.45})
    text = FormatMixin()._format_legacy_report(stats, old)
    assert "1,234,567 soʻm" in text and "8,765,432 soʻm" in text
    assert "Yangi lidlardan ochiq: 1" in text
    assert "Gaplashilgan" not in text and "Sifatli" not in text
    assert "$" not in text and "Daromad" not in text
    assert old.budget_text(old.revenue) == "nomaʼlum"


def test_incomplete_budget_is_unknown():
    from src.services.core.crm.daily_report.fetcher import _budget_total

    assert _budget_total([{"price": 10}, {}]) is None
    assert _budget_total([{"price": None}]) is None
    assert _budget_total([{"price": 0}]) == 0


def test_budget_history_roundtrip_preserves_units():
    current = models.CRMStats.from_dict({"revenue": 175000, "budget_currency": "UZS"})
    stored = models.CRMStats.from_dict(current.to_dict())
    assert stored.budget_text(stored.revenue) == "175,000 soʻm"
    assert stored.budget_text(stored.pipeline_value) == "nomaʼlum"
    legacy = models.CRMStats.from_dict({"revenue": 1750})
    assert legacy.budget_text(legacy.revenue) == "nomaʼlum"


def test_daily_tiers_count_each_lead_once_and_keep_unknowns():
    from src.services.core.crm.daily_report.fetcher import _recorded_tiers

    def field(enum):
        return {"field_id": 1551693, "values": [{"enum_id": enum}]}

    fields = [[field(1377101)], [field(1377103)], [field(1377105)], None,
              [field(1377101), field(1377103)], [field(123)], [field("1377101")]]
    counts = _recorded_tiers([{"custom_fields_values": f} for f in fields])
    assert counts == {"A": 1, "B": 1, "C": 1, "unknown": 4}
    stats = models.CRMStats.from_dict({"total_leads": 7, "recorded_tiers": counts})
    assert "A 1 | B 1 | C 1 | Nomaʼlum 4" in stats.new_lead_breakdown()
    assert "CRM toifalari" not in models.CRMStats.from_dict({"total_leads": 7}).new_lead_breakdown()
