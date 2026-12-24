"""Suhbat tahlilidan keyin CRM avtomatikasini ishga tushirish (runner uchun kirish nuqtasi).

Hech qachon exception tashlamaydi — asosiy qo'ng'iroq pipeline'ini to'xtatmasligi kerak.

Boshqaruv (agent_state):
- crm_automation:enabled  — default off: hech narsa qilinmaydi
- crm_automation:dry_run  — default on: faqat audit, AmoCRM'ga yozilmaydi
"""

import logging
from typing import Any, Dict, List, Mapping, Optional

from src.services.call_analytics.crm_actions import (
    CrmAction,
    CrmActionPlanner,
    FieldFillAction,
    FieldSuggestion,
    StageAction,
    TaskAction,
    filled_field_ids,
)
from src.services.call_analytics.crm_automation_config import (
    FIELD_MAP,
    FIELD_MEETING_FORMAT,
    NEED_BASED_OUTCOMES,
    STAGE_RULES,
    STATUS_UCHRASHUV,
)
from src.services.call_analytics.crm_automation_store import DbCrmAutomationStore
from src.services.call_analytics.crm_executor import CrmActionExecutor, ExecutionResult
from src.services.call_analytics.crm_required_fields import (
    Extraction,
    actions_from_tags,
    extract_from_transcript,
    load_required_fields,
    missing_names,
)
from src.services.core.crm.quiet_tag import is_quiet_lead
from src.services.core.sales_playbook import OUTCOME_MEETING
from src.services.core.salescoach_store.models import _maybe_await

logger = logging.getLogger(__name__)

DRY_RUN_KEY = "crm_automation:dry_run"
_OFF_VALUES = {"0", "false", "no", "off", "disabled"}


async def _is_dry_run(db: Any) -> bool:
    raw = await _maybe_await(db.get_state(DRY_RUN_KEY, "false"))
    return str(raw or "").strip().lower() not in _OFF_VALUES


def _with_evidence(analysis: Mapping[str, Any], found: Extraction) -> Dict[str, Any]:
    """Transkripsiyadagi dalillarni etap qoidalari oʻqiydigan kalitlarga aylantiradi."""
    confident = float(analysis.get("natija_ishonch") or 0) >= STAGE_RULES["min_confidence"]
    return {
        **analysis,
        "ehtiyoj_aniq": confident and found.need_stated and analysis.get("natija") in NEED_BASED_OUTCOMES,
        "uchrashuv_otdi": found.meeting_held,
    }


async def _plan_actions(amocrm: Any, lead_id: int, analysis: Dict[str, Any], transcript: str) -> List[CrmAction]:
    lead = await _maybe_await(amocrm.get_lead(lead_id))
    if not lead or int(lead.get("status_id") or 0) in STAGE_RULES["closed_statuses"]:
        return []
    fields, found = [], Extraction()
    in_sales = int(lead.get("status_id") or 0) in STAGE_RULES["pipeline_order"]
    if transcript and in_sales and analysis.get("rubrik_amal_qiladi"):
        fields = await load_required_fields(amocrm)
        # "Online" soʻzi savdo haqida ham aytiladi: format faqat uchrashuv kelishilganda soʻraladi.
        meeting = analysis.get("natija") == OUTCOME_MEETING or int(lead["status_id"]) == STATUS_UCHRASHUV
        asked = [f for f in fields if meeting or f.id != FIELD_MEETING_FORMAT]
        found = await extract_from_transcript(asked, lead, transcript)
        # Tahlil paytida sotuvchi kartani oʻzi toʻldirgan boʻlishi mumkin — ustidan yozilmasin.
        lead = await _maybe_await(amocrm.get_lead(lead_id))
        if not lead or int(lead.get("status_id") or 0) in STAGE_RULES["closed_statuses"]:
            return []
    planned = CrmActionPlanner(FIELD_MAP, STAGE_RULES).plan(_with_evidence(analysis, found), lead)
    fills = [a for a in planned if isinstance(a, (FieldFillAction, FieldSuggestion))]
    taken = filled_field_ids(lead) | {a.field_id for a in fills}
    for action in [*actions_from_tags(fields, lead), *found.actions]:
        if action.field_id not in taken:
            taken.add(action.field_id)
            fills.append(action)
    rest = [a for a in planned if isinstance(a, (StageAction, TaskAction))]
    for stage in [a for a in rest if isinstance(a, StageAction)]:
        missing = missing_names(fields, stage.to_status, lead, fills)
        if missing:
            rest.append(TaskAction(
                text="Suhbatda aytilmagan majburiy maydonlarni toʻldiring: " + ", ".join(missing)
            ))
    if is_quiet_lead(lead):
        rest = [a for a in rest if not isinstance(a, TaskAction)]
    return [*fills, *rest]


async def run_crm_automation(
    db: Any,
    amocrm: Any,
    lead_id: int,
    analysis: Dict[str, Any],
    responsible_user_id: Optional[int] = None,
    transcript: str = "",
) -> Optional[ExecutionResult]:
    if db is None or amocrm is None or not lead_id:
        return None
    try:
        store = DbCrmAutomationStore(db)
        if not await store.is_enabled():
            return None
        await store.initialize()
        actions = await _plan_actions(amocrm, int(lead_id), analysis, transcript)
        if not actions:
            return None
        executor = CrmActionExecutor(
            amocrm,
            store,
            dry_run=await _is_dry_run(db),
            responsible_user_id=responsible_user_id,
        )
        result = await executor.execute(int(lead_id), actions)
        logger.info(
            "[CRM AUTO] lead=%s dry_run=%s audits=%s skipped=%s suggestions=%s",
            lead_id, executor.dry_run, result.audit_ids, result.skipped_reason, result.suggestions,
        )
        return result
    except Exception as exc:  # noqa: BLE001 — pipeline'ni himoya qilish
        logger.error("[CRM AUTO] lead %s failed: %s", lead_id, exc)
        return None
