"""
AmoCRM period metrics aggregation logic.
"""
from __future__ import annotations

import time

from ..parallel.reports import ReportUnavailable
from typing import Any, Dict, List

from src.services.core.crm.daily_report.models import (
    PeriodMetrics,
)


def call_answered(call: Dict[str, Any]) -> bool:
    """Best-effort: AmoCRM call note counted answered if it has duration > 0."""
    params = call.get("params") or {}
    duration = params.get("duration") or call.get("duration") or 0
    try:
        return float(duration) > 0
    except (TypeError, ValueError):
        return False


def aggregate_period_metrics(
    won_status: Any,
    lost_status: Any,
    ptype: Any,
    start: Any,
    end: Any,
    *,
    leads_all: List[Dict],
    leads_created: List[Dict],
    leads_closed: List[Dict],
    contacts_new: List[Dict],
    companies_new: List[Dict],
    calls: List[Dict],
    tasks_all: List[Dict],
    tasks_created: List[Dict],
    tasks_done: List[Dict],
    user_names: Dict[int, str],
) -> PeriodMetrics:
    now = time.time()
    won_s, lost_s = won_status, lost_status

    m = PeriodMetrics(period_type=ptype, period_start=start, period_end=end)
    m.new_leads = len(leads_created)
    m.new_contacts = len(contacts_new)
    m.new_companies = len(companies_new)
    m.incoming_calls = sum(c.get("note_type") == "call_in" for c in calls)
    m.tasks_created = len(tasks_created)
    m.tasks_completed = len(tasks_done)
    m.calls_total = len(calls)
    m.calls_answered = sum(1 for c in calls if call_answered(c))

    _deals(m, leads_all, leads_closed, won_s, lost_s, now)
    _tasks(m, leads_all, tasks_all, won_s, lost_s, now)
    # Do not derive a seller or caller from the shared account on a public report.
    m.recompute_derived()
    return m


def _amount(lead):
    price = lead.get("price")
    if type(price) is not int or price < 0:
        raise ReportUnavailable
    return price


def _deals(metrics, leads, closed, won, lost, now):
    for lead in leads:
        if lead.get("status_id") in (won, lost):
            continue
        metrics.active_count += 1
        metrics.active_amount += _amount(lead)
        updated = lead.get("updated_at")
        if updated and now - updated >= 3 * 86400:
            metrics.stagnated_count += 1
    metrics.pipeline_value = metrics.active_amount
    for lead in closed:
        if lead.get("status_id") == won:
            metrics.won_count += 1
            metrics.won_amount += _amount(lead)
        elif lead.get("status_id") == lost:
            metrics.lost_count += 1
            metrics.lost_amount += _amount(lead)


def _tasks(metrics, leads, tasks, won, lost, now):
    without = {lead["id"] for lead in leads if lead.get("status_id") not in (won, lost)}
    for task in tasks:
        if task.get("is_completed"):
            continue
        metrics.tasks_open += 1
        till = task.get("complete_till")
        if till and till < now:
            metrics.tasks_overdue += 1
        if task.get("entity_type") == "leads":
            without.discard(task.get("entity_id"))
    metrics.leads_without_task = len(without)
