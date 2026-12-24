from datetime import datetime

from src.services.call_analytics.followup_date import infer_followup_due
from src.time_utils import get_local_timezone

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=get_local_timezone())


def test_picks_latest_future_date_with_suffix():
    due = infer_followup_due("2026-11-20 uchrashuvdan keyin 2027-01-01dan qayta bogʼlanish", NOW)
    assert (due.year, due.month, due.day, due.hour) == (2027, 1, 1, 10)


def test_ignores_past_and_missing_dates():
    assert infer_followup_due("2026-11-01 da gaplashildi", NOW) is None
    assert infer_followup_due("yanvarda qayta qoʻngʻiroq", NOW) is None
