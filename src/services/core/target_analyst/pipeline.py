"""Closed-loop Meta Target Analyst pipeline (Meta Ads + CRM attribution + Call AI -> TZ)."""
from __future__ import annotations

import json
import logging
import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence

from src.services.core.crm.ad_quality_analytics import (
    AdLeadRecord,
    AdQualitySummary,
    aggregate_by_ad_id,
)
from src.services.core.marketing import attribution_store
from src.services.core.marketing.loss_reasons import reason_name
from src.services.core.marketing.meta_capi_triggers import _qualified_status_ids
from src.services.core.target_analyst.analyst import (
    AdInsight,
    TargetDecision,
    evaluate_target_decisions,
    fetch_meta_ad_insights,
    format_target_analyst_report,
)
from src.services.core.target_analyst.creative_briefs import (
    CreativeBrief,
    CreativeInput,
    build_creative_briefs,
    format_creative_briefs_pack,
)

logger = logging.getLogger("TargetAnalystPipeline")

_DATA_DIR = Path(__file__).resolve().parents[4] / "data"
_DEFAULT_MAIN_DB = _DATA_DIR / "bot.db"


def _resolve_call_db_path(call_db_path: Optional[Path]) -> Optional[Path]:
    if call_db_path is not None:
        return call_db_path if call_db_path.exists() else None
    env_path = (os.getenv("SQLITE_DB_PATH") or "").strip()
    candidates = [
        *([Path(env_path)] if env_path else []),
        _DEFAULT_MAIN_DB,
        _DATA_DIR / "oisha.db",
    ]
    for path in candidates:
        if path.exists():
            return path
    return None


@dataclass(frozen=True)
class TargetPipelineResult:
    """Structured output of one closed-loop Target Analyst cycle."""

    ok: bool
    reason: str
    insights: tuple[AdInsight, ...]
    quality_summaries: tuple[AdQualitySummary, ...]
    decisions: tuple[TargetDecision, ...]
    briefs: tuple[CreativeBrief, ...]
    ads_with_crm_match: int
    calls_matched: int
    report_text: str


def _parse_objections(raw: Any) -> List[str]:
    if not raw:
        return []
    if isinstance(raw, (list, tuple)):
        return [str(x).strip() for x in raw if str(x).strip()]
    text = str(raw).strip()
    if not text or text in {"[]", "{}", "none", "null"}:
        return []
    if text.startswith("["):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                return [str(x).strip() for x in parsed if str(x).strip()]
        except ValueError:
            pass
    parts = [p.strip(" -•\t") for p in text.replace("\n", ",").split(",")]
    return [p for p in parts if p]


_CALL_QUERY_BOTH = (
    "SELECT lead_id, overall_score AS score, objections AS objections "
    "FROM call_analyses WHERE lead_id IN (SELECT value FROM json_each(?))"
)
_CALL_QUERY_SCORE_ONLY = (
    "SELECT lead_id, overall_score AS score, NULL AS objections "
    "FROM call_analyses WHERE lead_id IN (SELECT value FROM json_each(?))"
)
_CALL_QUERY_OBJ_ONLY = (
    "SELECT lead_id, NULL AS score, objections AS objections "
    "FROM call_analyses WHERE lead_id IN (SELECT value FROM json_each(?))"
)


def _load_call_signals(
    lead_ids: Iterable[int],
    call_db_path: Optional[Path] = None,
) -> Dict[int, Dict[str, Any]]:
    """Read average call score and extracted objections by amoCRM lead_id."""
    unique_ids = sorted({int(x) for x in lead_ids if x})
    db_path = _resolve_call_db_path(call_db_path)
    if not unique_ids or db_path is None:
        return {}
    try:
        with sqlite3.connect(db_path, timeout=5) as conn:
            conn.row_factory = sqlite3.Row
            tables = {
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name='call_analyses'"
                )
            }
            if "call_analyses" not in tables:
                return {}
            cols = {r[1] for r in conn.execute("PRAGMA table_info(call_analyses)")}
            has_score = "overall_score" in cols
            has_obj = "objections" in cols
            if has_score and has_obj:
                query = _CALL_QUERY_BOTH
            elif has_score:
                query = _CALL_QUERY_SCORE_ONLY
            elif has_obj:
                query = _CALL_QUERY_OBJ_ONLY
            else:
                return {}
            rows = [dict(r) for r in conn.execute(query, (json.dumps(unique_ids),)).fetchall()]
    except sqlite3.Error as exc:
        logger.warning("[TargetPipeline] call_analyses read skipped: %s", exc)
        return {}

    signals: Dict[int, Dict[str, Any]] = {}
    for row in rows:
        lid = int(row["lead_id"])
        bucket = signals.setdefault(lid, {"scores": [], "objections": []})
        raw_score = row["score"]
        if raw_score is not None and float(raw_score) > 0:
            bucket["scores"].append(float(raw_score))
        bucket["objections"].extend(_parse_objections(row["objections"]))
    return signals


def _row_stage_label(row: Mapping[str, Any], qualified_ids: set[int]) -> str:
    if row.get("lead_won") == 1:
        return "sotuv"
    if row.get("lead_won") == 0:
        return "sifatsiz"
    if row.get("status_id") in qualified_ids:
        return "sifatli"
    return "yangi"


def load_ad_lead_records(
    *,
    lookback_days: int = 14,
    attribution_db_path: Optional[Path] = None,
    call_db_path: Optional[Path] = None,
) -> tuple[List[AdLeadRecord], int]:
    """Join lead_attribution with call_analyses to build per-ad quality records."""
    attr_path = attribution_db_path or attribution_store._DB_PATH
    if not attr_path.exists():
        return [], 0
    try:
        with sqlite3.connect(attr_path, timeout=5) as conn:
            conn.row_factory = sqlite3.Row
            tables = {
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name='lead_attribution'"
                )
            }
            if "lead_attribution" not in tables:
                return [], 0
            rows = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT lead_id, ad_id, campaign_id, status_id, lead_won, loss_reason_id
                    FROM lead_attribution
                    WHERE COALESCE(ad_id, '') <> ''
                      AND created_at >= datetime('now', ?)
                    """,
                    (f"-{int(lookback_days)} days",),
                ).fetchall()
            ]
    except sqlite3.Error as exc:
        logger.warning("[TargetPipeline] lead_attribution read skipped: %s", exc)
        return [], 0

    qualified_ids = _qualified_status_ids()
    call_signals = _load_call_signals(
        [r["lead_id"] for r in rows if r["lead_id"]],
        call_db_path=call_db_path,
    )
    records: List[AdLeadRecord] = []
    calls_matched = 0
    for row in rows:
        lid = row["lead_id"]
        sig = call_signals.get(int(lid)) if lid else None
        if sig and (sig["scores"] or sig["objections"]):
            calls_matched += 1
        avg_score = (
            round(sum(sig["scores"]) / len(sig["scores"]), 1)
            if sig and sig["scores"]
            else None
        )
        objection = ""
        if sig and sig["objections"]:
            objection = sig["objections"][0]
        elif row["loss_reason_id"]:
            objection = reason_name(row["loss_reason_id"])
        records.append(
            AdLeadRecord(
                ad_id=str(row["ad_id"]),
                campaign_id=str(row["campaign_id"] or ""),
                stage=_row_stage_label(row, qualified_ids),
                call_score=avg_score,
                objection=objection,
            )
        )
    return records, calls_matched


def _build_crm_map(summaries: Sequence[AdQualitySummary]) -> Dict[str, Dict[str, Any]]:
    return {
        s.ad_id: {
            "total_leads": s.total_leads,
            "qualified_leads": s.qualified_leads,
            "junk_leads": s.junk_leads,
            "won_deals": s.won_deals,
            "avg_call_score": s.avg_call_score,
            "top_objections": s.top_objections,
        }
        for s in summaries
    }


def _collect_brief_inputs(
    decisions: Sequence[TargetDecision],
    crm_by_ad: Dict[str, Dict[str, Any]],
) -> List[CreativeInput]:
    candidates = [d for d in decisions if d.action in {"scale", "refresh_creative"}]
    if not candidates:
        candidates = list(decisions[:3])
    inputs: List[CreativeInput] = []
    for d in candidates:
        crm = crm_by_ad.get(d.ad_id) or {}
        objs = tuple(crm.get("top_objections") or ())
        inputs.append(
            CreativeInput(
                ad_name=d.ad_name,
                won_deals=d.won_deals,
                ctr=d.ctr,
                objections=objs,
            )
        )
    return inputs


def format_closed_loop_report(
    decisions: Sequence[TargetDecision],
    briefs: Sequence[CreativeBrief],
    *,
    ads_with_crm_match: int,
    calls_matched: int,
    max_ads: int = 8,
) -> str:
    """Format combined Target Analyst + CRM coverage + Creative TZ report."""
    sections = [format_target_analyst_report(decisions[:max_ads])]
    if decisions:
        if ads_with_crm_match == 0:
            sections.append(
                f"ℹ️ Qamrov: {len(decisions)} ta reklama tekshirildi, "
                "CRM/zapis bogʻlamasi hali topilmadi (faqat Meta koʻrsatkichlari)."
            )
        else:
            sections.append(
                f"ℹ️ Qamrov: {len(decisions)} ta reklama | "
                f"CRM bogʻlangan: {ads_with_crm_match} | Zapis topilgan lid: {calls_matched}"
            )
    if briefs:
        sections.append(format_creative_briefs_pack(briefs))
    return "\n\n".join(sections)


def run_target_analyst_cycle(
    *,
    date_preset: str = "last_3d",
    lookback_days: int = 14,
    brief_limit: int = 3,
    get_fn: Optional[Callable[..., Any]] = None,
    attribution_db_path: Optional[Path] = None,
    call_db_path: Optional[Path] = None,
    send_fn: Optional[Callable[[str], Any]] = None,
) -> TargetPipelineResult:
    """Run one complete Target Analyst + CRM quality + Creative TZ cycle."""
    fetched = fetch_meta_ad_insights(date_preset=date_preset, get_fn=get_fn)
    if not fetched.get("ok"):
        reason = str(fetched.get("reason") or f"http_{fetched.get('status_code')}")
        return TargetPipelineResult(
            ok=False,
            reason=reason,
            insights=(),
            quality_summaries=(),
            decisions=(),
            briefs=(),
            ads_with_crm_match=0,
            calls_matched=0,
            report_text="",
        )

    insights: List[AdInsight] = list(fetched.get("insights") or [])
    records, calls_matched = load_ad_lead_records(
        lookback_days=lookback_days,
        attribution_db_path=attribution_db_path,
        call_db_path=call_db_path,
    )
    summaries = aggregate_by_ad_id(records)
    crm_by_ad = _build_crm_map(summaries)
    insight_ids = {ins.ad_id for ins in insights}
    ads_with_crm_match = sum(1 for aid in insight_ids if aid in crm_by_ad)

    decisions = evaluate_target_decisions(insights, crm_by_ad=crm_by_ad)
    brief_inputs = _collect_brief_inputs(decisions, crm_by_ad)
    briefs = build_creative_briefs(brief_inputs, limit=brief_limit)
    report_text = format_closed_loop_report(
        decisions,
        briefs,
        ads_with_crm_match=ads_with_crm_match,
        calls_matched=calls_matched,
    )

    if send_fn is not None and decisions and report_text:
        send_fn(report_text)

    return TargetPipelineResult(
        ok=True,
        reason="ok",
        insights=tuple(insights),
        quality_summaries=tuple(summaries),
        decisions=tuple(decisions),
        briefs=tuple(briefs),
        ads_with_crm_match=ads_with_crm_match,
        calls_matched=calls_matched,
        report_text=report_text,
    )
