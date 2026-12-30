"""Fix rows that no longer apply are marked resolved, never on partial data."""
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.services.core import owner_panel as op

NOW = datetime(2026, 12, 30, 20, 5)


@pytest.mark.asyncio
async def test_only_rows_missing_from_today_are_resolved(monkeypatch):
    saved = [{"fields": {"fldX": f"2026-12|Tuzatish|{n}"}} for n in ("01", "07")]
    monkeypatch.setattr(op, "_at_list", AsyncMock(return_value=saved))
    sync = AsyncMock(return_value=True)
    monkeypatch.setattr(op, "sync_airtable", sync)
    rows = [{"fields": {"Kalit": "2026-12|Tuzatish|01"}}]
    assert await op.resolve_stale_fixes(rows, "2026-12", NOW) == 1
    fields = sync.await_args.args[0][0]["fields"]
    assert fields["Kalit"] == "2026-12|Tuzatish|07"
    assert fields["Holat"] == op.OK


@pytest.mark.asyncio
@pytest.mark.parametrize("errors,calls", [({}, 1), ({"amocrm": "down"}, 0)])
async def test_partial_data_never_resolves_rows(monkeypatch, errors, calls):
    data = {"month": "2026-12", "metrics": [], "fixes": [], "errors": errors}
    monkeypatch.setattr(op, "collect", AsyncMock(return_value=data))
    monkeypatch.setattr(op, "sync_airtable", AsyncMock(return_value=True))
    monkeypatch.setattr(op, "format_founder", lambda *a: "x")
    resolve = AsyncMock(side_effect=RuntimeError("airtable"))
    monkeypatch.setattr(op, "resolve_stale_fixes", resolve)
    result = await op.run_panel(MagicMock(), MagicMock(claim_job_run=AsyncMock()), None, NOW, mode="live", force=True)
    assert resolve.await_count == calls
    assert result["text"] == "x"
