"""Ishdan ketgan xodim davomatda nofaol qilinadi, yozuvi saqlanadi."""
import pytest

from src.services.core.attendance import bootstrap


class FakeDB:
    def __init__(self, employees):
        self.employees = employees  # telegram_id -> {"id", "is_active"}
        self.audits = []
        self.commits = 0

    async def execute(self, sql, params=()):
        if sql.startswith("SELECT id FROM employees WHERE telegram_id"):
            emp = self.employees.get(params[0])
            return [(emp["id"],)] if emp and emp["is_active"] else []
        if sql.startswith("UPDATE employees SET is_active = 0"):
            for emp in self.employees.values():
                if emp["id"] == params[0]:
                    emp["is_active"] = 0
            return []
        if "attendance_audit" in sql or "INSERT INTO" in sql:
            self.audits.append(params)
            return []
        return []

    async def commit(self):
        self.commits += 1


@pytest.mark.asyncio
async def test_former_staff_deactivated_not_deleted(monkeypatch):
    calls = []

    async def fake_log(db, **kw):
        calls.append(kw)

    monkeypatch.setattr(bootstrap.audit, "log", fake_log)
    db = FakeDB({7100000007: {"id": 7, "is_active": 1}, 7100000002: {"id": 3, "is_active": 1}})
    marked = await bootstrap.mark_former_staff(db)
    assert marked == ["Alfatoyiy Alfayor"]
    assert db.employees[7100000007] == {"id": 7, "is_active": 0}
    assert db.employees[7100000002]["is_active"] == 1
    assert calls and calls[0]["action"] == "employee_left"
    assert db.commits == 1
    # Ikkinchi marta hech narsa oʻzgarmaydi
    assert await bootstrap.mark_former_staff(db) == []


def test_former_staff_removed_everywhere():
    from src.services.core.attendance.team_schedules import TEAM_SCHEDULES
    from src.services.core.crm.team_roster import CANONICAL_STAFF
    from src.services.core.crm.tg_amo_bridge.analyzer import is_internal_team_member

    assert not {"alfatoyiy", "betayor"} & {m.slug for m in CANONICAL_STAFF}
    assert not [i for i in TEAM_SCHEDULES if i["name"] == "Alfatoy"]
    # Chatlari mijoz deb CRM ga tushmaydi
    assert is_internal_team_member(tg_user_id=7100000007)
    assert is_internal_team_member(tg_user_id=7100000008)
