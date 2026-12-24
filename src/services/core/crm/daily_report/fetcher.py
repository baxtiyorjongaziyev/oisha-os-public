"""
AmoCRM stats fetching and aggregation mixin.
"""
import asyncio
import logging
import requests
from datetime import date
from typing import Any, Dict, List, Optional

from src.services.core.crm.daily_report.models import (
    CRMStats,
    CRMWeeklyStats,
    PeriodMetrics,
    period_range,
    previous_week_range,
    report_bounds,
    report_today,
)

logger = logging.getLogger(__name__)


from ..parallel.reports import ReportUnavailable, report_source


def _required_budget(leads):
    value = _budget_total(leads)
    if value is None:
        raise ReportUnavailable
    return value


def _recorded_tiers(leads):
    """Read the recorded category; never infer a tier from status or price."""
    from src.services.core.instagram.leadgen_custom_fields import (
        ENUM_TIER_A, ENUM_TIER_B, ENUM_TIER_C, FIELD_LEAD_TIER,
    )

    labels = {ENUM_TIER_A: "A", ENUM_TIER_B: "B", ENUM_TIER_C: "C"}
    counts = {"A": 0, "B": 0, "C": 0, "unknown": 0}
    for lead in leads:
        fields = [f for f in lead.get("custom_fields_values") or []
                  if isinstance(f, dict) and f.get("field_id") == FIELD_LEAD_TIER]
        values = fields[0].get("values") if len(fields) == 1 else None
        tier = None
        if isinstance(values, list) and len(values) == 1 and isinstance(values[0], dict):
            tier = values[0].get("enum_id")
        key = labels.get(tier, "unknown") if type(tier) is int else "unknown"
        counts[key] += 1
    return counts


def _budget_total(leads):
    total = 0
    for lead in leads:
        price = lead.get("price")
        if type(price) is not int or price < 0:
            return None
        total += price
    return total


class AmoFetcherMixin:
    """Handles AmoCRM leads, calls, notes, and metrics fetching."""

    async def fetch_stats(self, for_date: Optional[date] = None) -> CRMStats:
        """AmoCRM'dan bugungi (yoki berilgan kun) statistika olish."""
        target = for_date or report_today()
        t_from, t_to = report_bounds(target, target)
        stats = CRMStats()
        stats.date_label = target.strftime("%b %d, %Y")

        snapshot = await report_source(t_from, t_to)
        logger.info("CRM report daily source=%s", "oisha" if snapshot is not None else "amocrm")
        if snapshot is None:
            leads = await self._get_leads_by_range(t_from, t_to)
            all_leads = await self._fetch_amocrm_collection("leads")
        else:
            all_leads, leads = snapshot[:2]

        stats.total_leads   = len(leads)
        stats.recorded_tiers = _recorded_tiers(leads)
        stats.won           = sum(1 for l in leads if l.get("status_id") == self.WON_STATUS)
        stats.lost          = sum(1 for l in leads if l.get("status_id") == self.LOST_STATUS)
        stats.budget_currency = "UZS"
        stats.revenue = _budget_total(
            lead for lead in leads if lead.get("status_id") == self.WON_STATUS
        )

        # A current open stage proves neither contact nor qualification.
        if all(type(lead.get("status_id")) is int and lead["status_id"] > 0 for lead in leads):
            stats.open_new = stats.total_leads - stats.won - stats.lost

        # Pipeline value
        stats.pipeline_value = _budget_total(
            lead for lead in all_leads
            if lead.get("status_id") not in [self.WON_STATUS, self.LOST_STATUS]
        )

        # A shared CRM account cannot establish seller identity or first contact time.
        calls = snapshot[5] if snapshot is not None else await self._fetch_amocrm_collection(
            "calls", {"filter[created_at][from]": t_from, "filter[created_at][to]": t_to},
        )
        stats.incoming_calls = sum(c.get("note_type") == "call_in" for c in calls)

        # Cache to history DB (offload sync SQLite off the event loop)
        await asyncio.to_thread(self._save_stats, target, stats)
        return stats

    async def fetch_weekly_stats(
        self,
        period_start: Optional[date] = None,
        period_end: Optional[date] = None,
    ) -> CRMWeeklyStats:
        """AmoCRM'dan haftalik sales snapshot olish."""
        if not period_start or not period_end:
            period_start, period_end = previous_week_range()

        t_from, t_to = report_bounds(period_start, period_end)

        snapshot = await report_source(t_from, t_to)
        logger.info("CRM report weekly source=%s", "oisha" if snapshot is not None else "amocrm")
        if snapshot:
            active_leads, new_leads, closed_leads, new_contacts, new_companies = snapshot[:5]
        else:
            created = {"filter[created_at][from]": t_from, "filter[created_at][to]": t_to}
            closed = {"filter[closed_at][from]": t_from, "filter[closed_at][to]": t_to}
            active_leads = await self._fetch_amocrm_collection("leads")
            new_leads = await self._fetch_amocrm_collection("leads", created)
            closed_leads = await self._fetch_amocrm_collection("leads", closed)
            new_contacts = await self._fetch_amocrm_collection("contacts", created)
            new_companies = await self._fetch_amocrm_collection("companies", created)
        active_leads = [lead for lead in active_leads
                        if lead.get("status_id") not in (self.WON_STATUS, self.LOST_STATUS)]

        won_leads = [
            lead for lead in closed_leads if lead.get("status_id") == self.WON_STATUS
        ]
        lost_leads = [
            lead for lead in closed_leads if lead.get("status_id") == self.LOST_STATUS
        ]

        return CRMWeeklyStats(
            period_start=period_start,
            period_end=period_end,
            active_leads=len(active_leads),
            active_amount=_required_budget(active_leads),
            won_leads=len(won_leads),
            won_amount=_required_budget(won_leads),
            lost_leads=len(lost_leads),
            lost_amount=_required_budget(lost_leads),
            new_leads=len(new_leads),
            new_companies=len(new_companies),
            new_contacts=len(new_contacts),
        )


    async def _get_leads_by_range(self, t_from: int, t_to: int) -> List[Dict]:
        """AmoCRM /api/v4/leads?filter[created_at][from]=..."""
        return await self._fetch_amocrm_collection(
            "leads",
            {"filter[created_at][from]": t_from, "filter[created_at][to]": t_to},
            page_size=50,
        )


    async def _fetch_amocrm_collection(
        self,
        collection: str,
        extra_params: Optional[Dict[str, Any]] = None,
        *,
        embedded_key: Optional[str] = None,
        page_size: int = 250,
        max_pages: int = 100,
    ) -> List[Dict[str, Any]]:
        """Legacy installations only. Never publish the prefix of a failed scan."""
        if not self._crm:
            raise ReportUnavailable
        try:
            key = embedded_key or collection
            url = f"{self._crm.base_url}/api/v4/{collection}"
            items, seen = [], set()
            for page in range(1, max_pages + 1):
                params = {"limit": page_size, "page": page, **(extra_params or {})}
                resp = await self._legacy_get(url, params)
                if resp.status_code == 204:
                    return items
                if resp.status_code != 200:
                    raise ReportUnavailable
                body = resp.json()
                batch = body["_embedded"][key]
                if not isinstance(batch, list):
                    raise ReportUnavailable
                for item in batch:
                    if not isinstance(item, dict):
                        raise ReportUnavailable
                    identifier = item.get("id")
                    if identifier is not None:
                        if identifier in seen:
                            raise ReportUnavailable
                        seen.add(identifier)
                items.extend(batch)
                if not (body.get("_links") or {}).get("next") and len(batch) < page_size:
                    return items
            raise ReportUnavailable
        except ReportUnavailable:
            raise
        except Exception as exc:
            raise ReportUnavailable from exc

    async def _legacy_get(self, url, params):
        if hasattr(self._crm, "_load_token") and not getattr(self._crm, "access_token", None):
            self._crm._load_token()

        async def get():
            if hasattr(self._crm, "_request_with_auth"):
                return await self._crm._request_with_auth(requests.get, url, params=params, timeout=30)
            return await asyncio.to_thread(
                requests.get, url, headers=self._crm._get_headers(), params=params, timeout=30,
            )

        resp = await get()
        if resp.status_code == 401 and hasattr(self._crm, "refresh_token"):
            if await asyncio.to_thread(self._crm.refresh_token):
                return await get()
        return resp

    def _aggregate_metrics(self, ptype, start, end, **kwargs) -> PeriodMetrics:
        from src.services.core.crm.daily_report.metrics_aggregator import aggregate_period_metrics
        return aggregate_period_metrics(
            self.WON_STATUS, self.LOST_STATUS, ptype, start, end, **kwargs
        )


    def _from_snapshot(self, ptype, start, end, snapshot):
        keys = ("leads_all", "leads_created", "leads_closed", "contacts_new",
                "companies_new", "calls", "tasks_all", "tasks_created",
                "tasks_done", "user_names")
        return self._aggregate_metrics(ptype, start, end, **dict(zip(keys, snapshot, strict=True)))

    async def fetch_metrics(self, ptype, anchor=None) -> PeriodMetrics:
        anchor = anchor or report_today()
        start, end = period_range(ptype, anchor)
        t_from, t_to = report_bounds(start, end)

        snapshot = await report_source(t_from, t_to)
        logger.info("CRM report period source=%s", "oisha" if snapshot is not None else "amocrm")
        if snapshot is not None:
            return self._from_snapshot(ptype, start, end, snapshot)

        fetch = self._fetch_amocrm_collection
        created = {"filter[created_at][from]": t_from, "filter[created_at][to]": t_to}
        closed = {"filter[closed_at][from]": t_from, "filter[closed_at][to]": t_to}
        done = {"filter[is_completed]": 1,
                "filter[updated_at][from]": t_from, "filter[updated_at][to]": t_to}
        open_tasks = {"filter[is_completed]": 0}

        (
            leads_all, leads_created, leads_closed,
            contacts_new, companies_new, calls,
            tasks_all, tasks_created, tasks_done,
        ) = await asyncio.gather(
            fetch("leads"),
            fetch("leads", created),
            fetch("leads", closed),
            fetch("contacts", created),
            fetch("companies", created),
            fetch("calls", created),
            fetch("tasks", open_tasks),
            fetch("tasks", {"filter[created_at][from]": t_from, "filter[created_at][to]": t_to}),
            fetch("tasks", done),
        )

        return self._aggregate_metrics(
            ptype, start, end,
            leads_all=leads_all, leads_created=leads_created, leads_closed=leads_closed,
            contacts_new=contacts_new, companies_new=companies_new, calls=calls,
            tasks_all=tasks_all, tasks_created=tasks_created, tasks_done=tasks_done,
            user_names={},
        )

