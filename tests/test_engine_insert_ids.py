"""Synthetic ERP writes with an independent SQLite connection per SQL statement."""
from contextlib import closing
import sqlite3
from unittest.mock import Mock

import pytest

from src.database_pool import DatabasePool
from src.services.core.finance.erp_schema import init_erp_tables
from src.services.core.finance.finance_engine import FinanceEngine
from src.services.core.hr_engine import HREngine
from src.services.core.project_engine import ProjectEngine


def _pool(path, *, drop_receipt=False):
    def execute(sql, params=()):
        with closing(sqlite3.connect(path, isolation_level=None)) as conn:
            conn.row_factory = sqlite3.Row
            rows = [dict(row) for row in conn.execute(sql, params)]
            if drop_receipt and sql.lstrip().startswith("INSERT"):
                return []
            return rows

    pool = Mock(spec=DatabasePool)
    pool.execute.side_effect = execute
    return pool


_CASES = [
    (HREngine, "add_employee", (None, "Synthetic", "designer", 1), "employees"),
    (HREngine, "record_kpi", (1, "2026-01", 1, 1, 1), "kpi_scores"),
    (ProjectEngine, "create_project", ("Synthetic", "Test", None, 1, None), "projects"),
    (FinanceEngine, "add_expense", ("test", None, 1, None, None), "expenses"),
    (FinanceEngine, "add_invoice", ("Synthetic", None, 1, None, None), "invoices"),
    (FinanceEngine, "request_advance", (1, 1, None), "advances"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("engine,method,args,table", _CASES)
async def test_insert_returns_the_persisted_id(tmp_path, engine, method, args, table):
    pool = _pool(tmp_path / "erp.sqlite")
    await init_erp_tables(pool)
    insert = getattr(engine(pool), method)
    first = await insert(*args)
    second = await insert(*args)
    persisted = await pool.execute(f"SELECT id FROM {table} ORDER BY id")
    if method == "record_kpi":
        assert second == first
        assert persisted == [{"id": first}]
    else:
        assert first != second
        assert persisted == [{"id": first}, {"id": second}]


@pytest.mark.asyncio
@pytest.mark.parametrize("engine,method,args,table", _CASES)
async def test_missing_receipt_never_replays_or_guesses_an_id(tmp_path, engine, method, args, table):
    pool = _pool(tmp_path / "erp.sqlite", drop_receipt=True)
    await init_erp_tables(pool)
    with pytest.raises(RuntimeError, match="did not return an ID"):
        await getattr(engine(pool), method)(*args)
    assert await pool.execute(f"SELECT COUNT(*) AS n FROM {table}") == [{"n": 1}]
