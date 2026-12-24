"""Tests for Stage 4 copywriter creative brief generator."""
from __future__ import annotations

from src.services.core.target_analyst.creative_briefs import (
    CreativeInput,
    build_creative_briefs,
    format_creative_briefs_pack,
)


def test_build_creative_briefs_prioritizes_winning_ads_and_objections():
    briefs = build_creative_briefs(
        [
            CreativeInput(ad_name="Kreativ A", won_deals=0, ctr=0.8, objections=("muddat",)),
            CreativeInput(ad_name="Kreativ B", won_deals=3, ctr=2.2, objections=("narx qimmat", "kafolat")),
        ],
        limit=3,
    )
    assert len(briefs) == 3
    assert briefs[0].target_objection == "narx qimmat"
    assert "haqiqiy sotuv" in briefs[0].hook
    assert briefs[1].target_objection == "kafolat"

    pack = format_creative_briefs_pack(briefs)
    assert "Kopirayter Agent" in pack
    assert "Kreativ B" in pack
