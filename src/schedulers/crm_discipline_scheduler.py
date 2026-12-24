"""CRM discipline and capacity archiver background schedulers."""

from __future__ import annotations

import asyncio
import logging

from src.context import app_ctx
from src.services.core.crm.amocrm_pipeline_config import (
    FARMER_PIPELINE_ID,
    SALES_PIPELINE_ID,
)
from src.services.core.crm.crm_guard import CRMGuard

logger = logging.getLogger("CRMDisciplineScheduler")


async def crm_discipline_loop() -> None:
    """Periodically check CRM pipeline discipline across sales and farmer pipelines."""
    while True:
        try:
            if app_ctx.msg_controller and app_ctx.msg_controller.crm:
                crm_guard = CRMGuard(
                    amo=app_ctx.msg_controller.crm.amocrm,
                    db=app_ctx.msg_controller.db,
                    bot=None,
                )
                await crm_guard.check_discipline(pipeline_id=SALES_PIPELINE_ID)
                await crm_guard.check_discipline(pipeline_id=FARMER_PIPELINE_ID)
        except Exception as e:
            logger.error("[CRM_GUARD_LOOP] Error: %s", e)
        await asyncio.sleep(7200)


async def crm_capacity_archiver_loop() -> None:
    """Check active AmoCRM deals count against 500 limit and auto-archive stagnant leads."""
    await asyncio.sleep(60)
    while True:
        try:
            logger.info("[ARCHIVER_LOOP] Active AmoCRM capacity check starting...")
            from src.services.core.crm.crm_archiver import CRMArchiver

            if app_ctx.msg_controller and app_ctx.msg_controller.crm:
                archiver = CRMArchiver(
                    amocrm=app_ctx.msg_controller.crm.amocrm,
                    db=app_ctx.msg_controller.db,
                )
                await archiver.init_tables()
                active_leads = await archiver.fetch_all_active_leads()
                active_count = len(active_leads)
                logger.info("[ARCHIVER_LOOP] Active sdelkas: %s / 500 limit", active_count)

                if active_count >= 480:
                    logger.warning(
                        "[ARCHIVER_LOOP] Active sdelkas count %s exceeds threshold of 480! Autocleaning...",
                        active_count,
                    )
                    stagnant = await archiver.get_stagnant_leads(max_stagnant_days=21)
                    if stagnant:
                        targets = stagnant[:30]
                        # Closing a deal (Closed Lost) is an irreversible business
                        # decision — never auto-execute it unattended. Only report
                        # candidates; an owner must review and archive manually
                        # (e.g. via crm_cleaner_cli.py --apply).
                        lead_ids = [lead.get("id") for lead in targets]
                        logger.warning(
                            "[ARCHIVER_LOOP] %s stagnant lead(s) candidate for archiving "
                            "(NOT auto-archived — owner review required): %s",
                            len(lead_ids),
                            lead_ids,
                        )
                    else:
                        logger.info("[ARCHIVER_LOOP] No stagnant leads found.")
        except Exception as e:
            logger.error("[ARCHIVER_LOOP] Error in capacity archiver loop: %s", e)
        await asyncio.sleep(21600)


async def stage_task_closer_loop() -> None:
    """Close old tasks proven done by the seller's conversation once a deal moves forward."""
    await asyncio.sleep(180)
    while True:
        try:
            from src.services.core.crm import stage_task_closer

            if stage_task_closer.enabled() and app_ctx.msg_controller and app_ctx.msg_controller.crm:
                await stage_task_closer.run_once(app_ctx.msg_controller.crm.amocrm)
        except Exception as e:
            logger.error("[STAGE_TASK_LOOP] Error: %s", e)
        await asyncio.sleep(600)
