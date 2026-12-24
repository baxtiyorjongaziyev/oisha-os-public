"""Synthetic Meta forms. No CRM writes."""
import pytest

from src.services.core.instagram import leadgen_custom_fields as fields
from src.services.core.crm.daily_report.fetcher import _recorded_tiers


@pytest.mark.parametrize("answer, expected", [
    (None, "unknown"), ("", "unknown"), ("other", "unknown"),
    ("Yangi biznes", "B"), ("Mahsulotim bor", "A"),
    ("Rebrending", "B"), ("Rivojlantirish", "B"),
])
def test_form_tier_requires_recognized_stage(answer, expected):
    form = {} if answer is None else {"biznes_holati": answer}
    values = fields.extract_lead_custom_fields(form, leadgen_id="synthetic")
    ids = {field["field_id"] for field in values}
    assert fields.FIELD_META_LEAD_ID in ids
    assert (fields.FIELD_LEAD_TIER in ids) == (expected != "unknown")
    counts = _recorded_tiers([{"custom_fields_values": values}])
    assert counts[expected] == 1 and sum(counts.values()) == 1
