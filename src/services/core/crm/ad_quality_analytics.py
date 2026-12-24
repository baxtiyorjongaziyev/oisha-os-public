"""Per-ad (ad_id) lead quality, call score, and objection analytics (Stage 2)."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence


@dataclass(frozen=True)
class AdLeadRecord:
    """Single lead/call record linked to a Meta ad_id."""

    ad_id: str
    ad_name: str = ""
    campaign_id: str = ""
    stage: str = ""
    call_score: Optional[float] = None
    objection: str = ""


@dataclass(frozen=True)
class AdQualitySummary:
    """Aggregated lead quality & sales outcome for one Meta ad_id."""

    ad_id: str
    ad_name: str
    campaign_id: str
    total_leads: int
    qualified_leads: int
    junk_leads: int
    won_deals: int
    avg_call_score: Optional[float]
    top_objections: tuple[str, ...]
    verdict: str  # "scale" | "keep" | "pause"


_QUALIFIED_HINTS = ("sifatli", "qualified", "uchrashuv", "meeting", "kvalifikatsiya")
_JUNK_HINTS = ("sifatsiz", "spam", "junk", "yopilmadi", "lost")
_WON_HINTS = ("sotuv", "won", "yopildi")


def _classify_verdict(total: int, qualified: int, junk: int, won: int) -> str:
    if won > 0 or (total >= 3 and qualified / max(total, 1) >= 0.5):
        return "scale"
    if total >= 3 and junk / max(total, 1) >= 0.6 and won == 0:
        return "pause"
    return "keep"


def aggregate_by_ad_id(records: Iterable[AdLeadRecord]) -> List[AdQualitySummary]:
    """Group lead/call records by ad_id and compute quality + verdict."""
    grouped: Dict[str, List[AdLeadRecord]] = defaultdict(list)
    for rec in records:
        aid = (rec.ad_id or "").strip()
        if aid:
            grouped[aid].append(rec)

    summaries: List[AdQualitySummary] = []
    for aid, items in grouped.items():
        ad_name = next((i.ad_name for i in items if i.ad_name), aid)
        campaign_id = next((i.campaign_id for i in items if i.campaign_id), "")
        qualified = 0
        junk = 0
        won = 0
        scores: List[float] = []
        objections: Counter[str] = Counter()

        for item in items:
            st = (item.stage or "").strip().lower()
            if any(h in st for h in _WON_HINTS):
                won += 1
                qualified += 1
            elif any(h in st for h in _QUALIFIED_HINTS):
                qualified += 1
            elif any(h in st for h in _JUNK_HINTS):
                junk += 1
            if item.call_score is not None:
                scores.append(float(item.call_score))
            obj = (item.objection or "").strip()
            if obj:
                objections[obj] += 1

        avg_score = round(sum(scores) / len(scores), 1) if scores else None
        top_obj = tuple(name for name, _ in objections.most_common(3))
        verdict = _classify_verdict(len(items), qualified, junk, won)
        summaries.append(
            AdQualitySummary(
                ad_id=aid,
                ad_name=ad_name,
                campaign_id=campaign_id,
                total_leads=len(items),
                qualified_leads=qualified,
                junk_leads=junk,
                won_deals=won,
                avg_call_score=avg_score,
                top_objections=top_obj,
                verdict=verdict,
            )
        )

    return sorted(summaries, key=lambda s: (s.won_deals, s.qualified_leads, s.total_leads), reverse=True)


def format_ad_quality_report(summaries: Sequence[AdQualitySummary]) -> str:
    """Format per-ad quality & call-score report for Telegram."""
    if not summaries:
        return "Reklama (ad_id) kesimida hali yetarli maʼlumot yoʻq."
    lines = ["📊 Reklama (ad_id) kesimida lid sifati va zapis tahlili:"]
    badges = {"scale": "🟢 KUCHAYTIRISH", "keep": "🟡 KUZATISH", "pause": "🔴 OʻCHIRISH"}
    for s in summaries:
        score_txt = f"{s.avg_call_score}/10" if s.avg_call_score is not None else "—"
        obj_txt = ", ".join(s.top_objections) if s.top_objections else "yoʻq"
        lines.append(
            f"• {s.ad_name} ({s.ad_id}) [{badges.get(s.verdict, s.verdict)}]\n"
            f"  Lid: {s.total_leads} | Sifatli: {s.qualified_leads} | Sifatsiz: {s.junk_leads} | Sotuv: {s.won_deals} | Zapis: {score_txt}\n"
            f"  Eʼtirozlar: {obj_txt}"
        )
    return "\n".join(lines)
