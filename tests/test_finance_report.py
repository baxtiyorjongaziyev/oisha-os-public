"""Exercise the actual team query against a temporary SQLite database."""
import pytest


@pytest.mark.asyncio
async def test_finance_report(tmp_path):
    from src.database import Database
    from src.services.core.enterprise_reporter import EnterpriseReporter

    db = Database(str(tmp_path / "team.db"))
    try:
        await db.users.init_table()
        await db.upsert_user(101, "Synthetic <A>", role="designer")
        await db.upsert_user(102, "Synthetic B")
        report = await EnterpriseReporter(db=db).get_team_efficiency_report()
        assert "Synthetic &lt;A&gt;" in report and "designer" in report
        assert "Synthetic B" not in report
        assert "100% KPI" not in report
        assert "KPI hisoblanmagan" in report
    finally:
        await db.close()
