"""Auditor upsell bitimiga ikkinchi («Keyingi qadam») vazifa qoʻymaydi."""
from __future__ import annotations

import asyncio

from src.services.core.crm.auditor.audit_actions import _create_follow_up
from src.services.core.leads.upsell import UPSELL_TASK_PREFIX, has_open_upsell_task


class FakeAuditor:
    def __init__(self):
        self.tasks = []

        class Amo:
            async def create_task(inner, **kw):
                self.tasks.append(kw)
                return True

            def add_lead_note(inner, *a):
                return True

        self.amocrm = Amo()

    def is_duplicate_task(self, text, existing):
        return False


UPSELL = {"text": f"{UPSELL_TASK_PREFIX} Patentlash taklifi (oldingi bitim #1)", "is_completed": False}


def run(existing):
    aud = FakeAuditor()
    asyncio.run(_create_follow_up(aud, {"responsible_user_id": 5}, 10, "Mijozga qoʻngʻiroq qiling", existing))
    return aud.tasks


def test_skips_when_open_upsell_task():
    assert run([UPSELL]) == []


def test_creates_when_upsell_task_done_or_absent():
    assert len(run([dict(UPSELL, is_completed=True)])) == 1
    assert len(run([{"text": "Boshqa vazifa", "is_completed": False}])) == 1
    assert len(run([])) == 1


def test_helper():
    assert has_open_upsell_task([UPSELL])
    assert not has_open_upsell_task(None)
