"""Synthetic SQLite plans for the recurring owner lookup."""
from contextlib import closing
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.services.core.crm.tg_amo_bridge import store
from src.services.core.leads import owner_claim


@pytest.mark.asyncio
async def test_owner_scan_bootstraps_after_bridge_startup_failure():
    with closing(sqlite3.connect(":memory:")) as db:
        pool = SimpleNamespace(execute=AsyncMock(side_effect=db.execute), commit=AsyncMock(side_effect=db.commit))
        assert not await owner_claim._prepare_indexes(pool)
        db.execute(store._DDL)
        db.execute(store._LINKS_DDL)
        db.execute("INSERT INTO tg_amo_chat_links(tg_user_id,linked_lead_id) VALUES(1,42)")
        for direction in ("tg_in", "tg_out"):
            db.execute("INSERT INTO tg_amo_messages(amo_msg_id,tg_user_id,account_key,direction) "
                       "VALUES(?,1,'owner',?)", (direction, direction))
        assert await owner_claim._prepare_indexes(pool)
        assert await owner_claim._prepare_indexes(pool)
        plan = [r[3] for r in db.execute("EXPLAIN QUERY PLAN " + owner_claim.TG)]
        assert any("SEARCH m " in line and "created_at>?" in line for line in plan)
        assert any("SEARCH i " in line and "tg_user_id=?" in line and "created_at>?" in line for line in plan)
        assert db.execute(owner_claim.TG).fetchall() == [(42, 1, None)]
