import asyncio
from datetime import datetime, timedelta, timezone

from src.agents.agent_tools.crm_actions import CrmActionsMixin


class _Amo:
    def __init__(self):
        self.calls = []

    async def create_task(self, lead_id, text, complete_till):
        self.calls.append((lead_id, text, complete_till))
        return {"id": 1}


class _Tool(CrmActionsMixin):
    def __init__(self):
        self.amocrm = _Amo()

    async def _resolve_lead_context(self, user_id=None, lead_id=None):
        return {"lead_id": lead_id}

    async def _log_action(self, *a, **k):
        return None


def _run(**kw):
    tool = _Tool()
    res = asyncio.run(tool._create_followup_task(title="Eslatma", lead_id=1, **kw))
    return tool, res


def test_due_at_naive_is_tashkent():
    tomorrow = (datetime.now(timezone(timedelta(hours=5))) + timedelta(days=1)).replace(
        hour=11, minute=0, second=0, microsecond=0, tzinfo=None
    )
    tool, res = _run(due_at=tomorrow.isoformat())
    assert res["success"], res
    ts = tool.amocrm.calls[0][2]
    assert ts == int(tomorrow.replace(tzinfo=timezone(timedelta(hours=5))).timestamp())


def test_due_at_past_rejected():
    tool, res = _run(due_at="2025-03-14T11:00:00")
    assert not res["success"]
    assert "oʻtib ketgan" in res["error"]
    assert not tool.amocrm.calls


def test_due_in_hours():
    tool, res = _run(due_in_hours=18)
    assert res["success"], res
    assert tool.amocrm.calls
