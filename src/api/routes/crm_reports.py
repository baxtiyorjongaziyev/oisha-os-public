"""CRM davriy hisobotlar API — kunlik / haftalik / oylik.

`GET /api/crm/reports?period=daily|weekly|monthly` bitta manbadan
(`CRMPeriodReporter.build`) to'liq metrika JSON qaytaradi. Telegram matni
va dashboard raqamlari shu yerdan keladi.
"""
from __future__ import annotations

import logging
from typing import Literal

from fastapi import APIRouter, Response

from src.api.rbac import Permission, Principal, require_permissions
from src.api.routes.state import api_state
from src.services.core.crm.daily_report import CRMPeriodReporter
from src.services.core.crm.daily_report.models import PeriodType
from src.services.core.crm.parallel import runtime
from src.services.core.crm.parallel.reports import ReportUnavailable

router = APIRouter(prefix="/api/crm", tags=["crm-reports"])
logger = logging.getLogger(__name__)

_principal_dep = require_permissions(Permission.DASHBOARD_READ)


def _resolve_amocrm():
    if api_state.amocrm_instance:
        return api_state.amocrm_instance
    try:
        from src.api.routes.amocrm_integration import _get_amocrm_instance
        return _get_amocrm_instance()
    except Exception as exc:
        logger.debug("[crm-reports] amocrm lookup failed: %s", exc)
        return None


@router.get("/reports")
async def crm_reports(
    response: Response,
    period: Literal["daily", "weekly", "monthly"] = "daily",
    principal: Principal = _principal_dep,
):
    response.headers["Cache-Control"] = "no-store"
    use_mirror = runtime.enabled()
    amocrm = None if use_mirror else _resolve_amocrm()
    unavailable = {"available": False, "period": period}
    if not use_mirror and amocrm is None:
        return unavailable
    try:
        result = await CRMPeriodReporter(amocrm=amocrm).build(PeriodType(period))
    except ReportUnavailable:
        return unavailable
    if not result.fetch_ok:
        return unavailable
    prior = result.previous.to_dict() if result.previous else None
    deltas = dict(result.deltas)
    if use_mirror and prior is not None:
        # The current open pipeline cannot reconstruct a historical balance.
        for key in ("active_count", "active_amount", "pipeline_value", "stagnated_count",
                    "tasks_open", "tasks_overdue", "leads_without_task"):
            prior.pop(key, None)
            deltas.pop(key, None)
    return {
        "available": True,
        "source": "oisha" if use_mirror else "amocrm",
        "period": period,
        "period_start": result.period_start.isoformat(),
        "period_end": result.period_end.isoformat(),
        "metrics": result.metrics.to_dict(),
        "previous": prior,
        "deltas": deltas,
        "telegram_text": result.telegram_text,
    }
