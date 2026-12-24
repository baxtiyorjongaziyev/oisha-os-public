"""
CRM Guard — AmoCRM intizomini nazorat qiluvchi agent.
Vazifasi: Zadachasi yo'q lidlarni topish va jazolash/ogohlantirish.
"""

import asyncio
import logging
from typing import List, Dict
from src.services.core.crm.quiet_tag import is_quiet_lead
from src.services.core.crm.amocrm_sync import AmoCRMSync
from src.services.core.crm.amocrm_pipeline_config import (
    LEGACY_CLOSER_PIPELINE_ID,
    SALES_PIPELINE_ID,
)

logger = logging.getLogger("CRMGuard")


class CRMGuard:
    def __init__(self, amo: AmoCRMSync, db, bot=None, nagger=None):
        self.amo = amo
        self.db = db
        self.bot = bot
        self.nagger = nagger
        self.HUNTER_PIPELINE = SALES_PIPELINE_ID
        self.CLOSER_PIPELINE = LEGACY_CLOSER_PIPELINE_ID

    async def check_discipline(self, pipeline_id: int):
        """
        Pipeline'dagi barcha lidlarni tekshiradi.
        Zadachasi yo'qlarni aniqlaydi.
        """
        logger.info(f"[GUARD] {pipeline_id} pipeline tekshirilyapti...")
        leads = await self._get_active_leads(pipeline_id)
        if not leads:
            logger.info(
                f"[GUARD] {pipeline_id} pipeline uchun tekshiriladigan aktiv lead topilmadi."
            )
            return

        # Fetch all active tasks to avoid N+1 problem
        tasks = await self._get_all_active_tasks()
        leads_with_tasks = {
            t.get("entity_id") for t in tasks if t.get("entity_type") == "leads"
        }

        # Group leads by manager
        manager_map = {}
        for lead in leads:
            if lead["id"] not in leads_with_tasks:
                m_id = lead.get("responsible_user_id")
                if m_id not in manager_map:
                    manager_map[m_id] = []
                manager_map[m_id].append(lead)

        # Notify managers who have leads without tasks or stagnant leads
        if self.nagger:
            from src.services.core.crm.team_roster import get_active_staff

            staff_by_amo_id = {
                m.amocrm_user_id: m.name
                for m in get_active_staff(include_owner=True)
                if m.amocrm_user_id is not None
            }
            for m_id, problem_leads in manager_map.items():
                if problem_leads:
                    m_name = staff_by_amo_id.get(m_id) or f"Menejer #{m_id}"
                    await self.nagger.nag_about_stagnation(m_id, m_name, problem_leads)

    async def _get_active_leads(self, pipeline_id: int) -> List[Dict]:
        """AmoCRM'dan aktiv lidlarni olish."""
        import requests

        url = f"{self.amo.base_url}/api/v4/leads"
        params = {"filter[pipeline_id]": pipeline_id, "limit": 50}
        try:
            resp = await asyncio.to_thread(requests.get, url, headers=self.amo._get_headers(), params=params, timeout=30)
            if resp.status_code == 200:
                leads = resp.json().get("_embedded", {}).get("leads", [])
                return [lead for lead in leads if not is_quiet_lead(lead)]
            return []
        except Exception as e:
            logger.error(f"[GUARD] Lead fetch failed: {e}")
            return []

    async def _get_all_active_tasks(self) -> List[Dict]:
        """Barcha aktiv vazifalarni bir marta olish."""
        import requests

        url = f"{self.amo.base_url}/api/v4/tasks"
        params = {"filter[is_completed]": 0, "limit": 250}
        try:
            resp = await asyncio.to_thread(requests.get, url, headers=self.amo._get_headers(), params=params, timeout=30)
            if resp.status_code == 200:
                return resp.json().get("_embedded", {}).get("tasks", [])
            return []
        except Exception as e:
            logger.error(f"[GUARD] Bulk task fetch failed: {e}")
            return []
