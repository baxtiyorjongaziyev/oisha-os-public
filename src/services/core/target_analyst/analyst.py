"""3-hour Meta Ads Target Analyst (Stage 3): CTR/CPM/CPC/Frequency + CRM quality."""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence

import requests

logger = logging.getLogger("TargetAnalyst")


@dataclass(frozen=True)
class AdInsight:
    """Normalized Meta Marketing API ad-level insight."""

    ad_id: str
    ad_name: str
    campaign_name: str
    spend: float
    impressions: int
    reach: int
    frequency: float
    ctr: float
    cpm: float
    cpc: float
    leads: int


@dataclass(frozen=True)
class TargetDecision:
    """Actionable 3-hour target decision for one ad."""

    ad_id: str
    ad_name: str
    campaign_name: str
    spend: float
    ctr: float
    cpm: float
    cpc: float
    frequency: float
    leads: int
    won_deals: int
    action: str  # "scale" | "refresh_creative" | "pause" | "keep"
    reason: str


def _extract_leads(actions: Sequence[Dict[str, Any]] | None) -> int:
    if not actions:
        return 0
    for act in actions:
        atype = str(act.get("action_type") or "").lower()
        if atype in ("lead", "onsite_conversion.lead_grouped", "offsite_conversion.fb_pixel_lead"):
            return int(float(act.get("value") or 0))
    return 0


def parse_ad_insights(rows: Iterable[Dict[str, Any]]) -> List[AdInsight]:
    """Parse raw Meta Marketing API /insights rows into AdInsight objects."""
    out: List[AdInsight] = []
    for r in rows:
        ad_id = str(r.get("ad_id") or "").strip()
        if not ad_id:
            continue
        out.append(
            AdInsight(
                ad_id=ad_id,
                ad_name=str(r.get("ad_name") or ad_id).strip(),
                campaign_name=str(r.get("campaign_name") or "").strip(),
                spend=float(r.get("spend") or 0.0),
                impressions=int(float(r.get("impressions") or 0)),
                reach=int(float(r.get("reach") or 0)),
                frequency=float(r.get("frequency") or 0.0),
                ctr=float(r.get("ctr") or 0.0),
                cpm=float(r.get("cpm") or 0.0),
                cpc=float(r.get("cpc") or 0.0),
                leads=_extract_leads(r.get("actions")),
            )
        )
    return out


def fetch_meta_ad_insights(
    *,
    date_preset: str = "last_3d",
    get_fn: Optional[Callable[..., Any]] = None,
) -> Dict[str, Any]:
    """Fetch ad-level insights from Meta Marketing API when configured."""
    account_id = (os.getenv("META_AD_ACCOUNT_ID") or "").strip()
    token = (os.getenv("META_ADS_ACCESS_TOKEN") or os.getenv("META_ACCESS_TOKEN") or "").strip()
    if not account_id or not token:
        return {"ok": False, "reason": "not_configured", "insights": []}

    act = account_id if account_id.startswith("act_") else f"act_{account_id}"
    ver = (os.getenv("META_GRAPH_API_VERSION") or "v19.0").strip() or "v19.0"
    url = f"https://graph.facebook.com/{ver}/{act}/insights"
    params = {
        "access_token": token,
        "level": "ad",
        "date_preset": date_preset,
        "fields": "ad_id,ad_name,campaign_name,spend,impressions,reach,frequency,ctr,cpm,cpc,actions",
        "limit": 100,
    }
    getter = get_fn or requests.get
    resp = getter(url, params=params, timeout=20)
    status = getattr(resp, "status_code", 0)
    if status < 200 or status >= 300:
        logger.warning("[TargetAnalyst] Meta insights HTTP %s", status)
        return {"ok": False, "status_code": status, "insights": []}
    data = resp.json().get("data") or []
    return {"ok": True, "insights": parse_ad_insights(data)}


def evaluate_target_decisions(
    insights: Sequence[AdInsight],
    crm_by_ad: Optional[Dict[str, Dict[str, Any]]] = None,
) -> List[TargetDecision]:
    """Combine Meta ad metrics with CRM quality/won data to produce decisions."""
    crm_map = crm_by_ad or {}
    decisions: List[TargetDecision] = []
    for ins in insights:
        crm = crm_map.get(ins.ad_id) or {}
        won = int(crm.get("won_deals") or 0)
        qualified = int(crm.get("qualified_leads") or 0)

        if won > 0 or (qualified >= 3 and ins.ctr >= 1.0):
            action = "scale"
            reason = f"Sotuv={won}, Sifatli={qualified}, CTR={ins.ctr:.2f}% — byudjetni oshirish"
        elif ins.frequency >= 3.0 and ins.ctr < 0.9:
            action = "refresh_creative"
            reason = f"Chastota={ins.frequency:.1f} (charchagan), CTR={ins.ctr:.2f}% — kreativni yangilash"
        elif ins.spend >= 20.0 and ins.leads == 0 and qualified == 0:
            action = "pause"
            reason = f"Xarajat=${ins.spend:.2f}, lid va sifatli mijoz yoʻq — toʻxtatish"
        else:
            action = "keep"
            reason = f"CTR={ins.ctr:.2f}%, CPM=${ins.cpm:.2f} — kuzatishda"

        decisions.append(
            TargetDecision(
                ad_id=ins.ad_id,
                ad_name=ins.ad_name,
                campaign_name=ins.campaign_name,
                spend=ins.spend,
                ctr=ins.ctr,
                cpm=ins.cpm,
                cpc=ins.cpc,
                frequency=ins.frequency,
                leads=ins.leads,
                won_deals=won,
                action=action,
                reason=reason,
            )
        )
    return sorted(decisions, key=lambda d: (d.won_deals, d.spend), reverse=True)


def format_target_analyst_report(decisions: Sequence[TargetDecision]) -> str:
    """Format 3-hour Target Analyst summary card for Telegram."""
    if not decisions:
        return "🎯 Target Tahlilchi (3 soatlik): faol reklama maʼlumotlari topilmadi."
    badges = {
        "scale": "🟢 BYUDJET QOʻSHISH",
        "refresh_creative": "🟠 KREATIV YANGILASH",
        "pause": "🔴 OʻCHIRISH",
        "keep": "🟡 KUZATISH",
    }
    lines = ["🎯 Target Tahlilchi (har 3 soatlik hisobot):"]
    for d in decisions:
        lines.append(
            f"• {d.ad_name} ({d.ad_id}) [{badges.get(d.action, d.action)}]\n"
            f"  Xarajat: ${d.spend:.2f} | CTR: {d.ctr:.2f}% | CPM: ${d.cpm:.2f} | Chastota: {d.frequency:.1f} | Lid: {d.leads} | Sotuv: {d.won_deals}\n"
            f"  Qaror: {d.reason}"
        )
    return "\n".join(lines)
