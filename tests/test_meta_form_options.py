"""Synthetic Meta forms. Option IDs checked against amoCRM on 2026-12-19."""
import pytest

from src.services.core.instagram.leadgen_custom_fields import extract_lead_custom_fields


@pytest.mark.parametrize("sector,expected", [
    ("savdo", 965757), ("ishlab chiqarish", 965755), ("xizmat", 965753),
    ("maktab", 965751), ("IT", 965759), ("klinika", 965759), ("boshqa", 965759),
])
def test_sector_uses_configured_choices_and_keeps_source(sector, expected):
    fields = extract_lead_custom_fields({"soha": sector}, leadgen_id="synthetic")
    values = {field["field_id"]: field["values"][0] for field in fields}
    assert values[1034673] == {"enum_id": expected}
    assert values[1554007] == {"value": "synthetic"}
    assert values[1034663] == {"enum_id": 965711}


@pytest.mark.parametrize("goal,expected", [
    ("himoya", 1375123), ("ishonch", 965737), ("mashhur", 965737),
    ("premium imij", 965733), ("rebrending", 965735), ("boshqa", 965737),
])
def test_goal_uses_configured_choices(goal, expected):
    fields = extract_lead_custom_fields({"maqsad": goal})
    assert {"field_id": 1034669, "values": [{"enum_id": expected}]} in fields


def test_empty_form_does_not_invent_a_sector_or_goal():
    assert not {1034673, 1034669}.intersection(
        field["field_id"] for field in extract_lead_custom_fields({})
    )
