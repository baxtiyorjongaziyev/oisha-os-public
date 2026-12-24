"""3-hour Meta Target Analyst package (Stage 3-4 closed loop)."""
from src.services.core.target_analyst.analyst import (
    AdInsight,
    TargetDecision,
    evaluate_target_decisions,
    fetch_meta_ad_insights,
    format_target_analyst_report,
    parse_ad_insights,
)
from src.services.core.target_analyst.creative_briefs import (
    CreativeBrief,
    CreativeInput,
    build_creative_briefs,
    format_creative_briefs_pack,
)
from src.services.core.target_analyst.pipeline import (
    TargetPipelineResult,
    format_closed_loop_report,
    load_ad_lead_records,
    run_target_analyst_cycle,
)

__all__ = [
    "AdInsight",
    "CreativeBrief",
    "CreativeInput",
    "TargetDecision",
    "TargetPipelineResult",
    "build_creative_briefs",
    "evaluate_target_decisions",
    "fetch_meta_ad_insights",
    "format_closed_loop_report",
    "format_creative_briefs_pack",
    "format_target_analyst_report",
    "load_ad_lead_records",
    "parse_ad_insights",
    "run_target_analyst_cycle",
]
