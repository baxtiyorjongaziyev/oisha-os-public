import json

import httpx
import pytest
from pydantic import SecretStr

from src.services.core import airtable_config
from src.services.core.finance import pnl_sync
from tests.test_pnl_sync_security import _mock_airtable


@pytest.mark.asyncio
async def test_pnl_sync_respects_period_override(monkeypatch):
    monkeypatch.setattr(
        airtable_config.settings,
        "AIRTABLE_API_KEY",
        SecretStr("unit-test-secret"),
        raising=False,
    )
    patches = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "PATCH":
            patches.append(json.loads(request.content))
            return httpx.Response(200, json={"records": []})
        if pnl_sync.PNL_TABLE_ID in request.url.path:
            months = [("recOct", "2026-10"), ("recNov", "2026-11")]
            return httpx.Response(
                200,
                json={"records": [{"id": i, "fields": {"Oy nomi": m}} for i, m in months]},
            )
        fields = {
            "Sana": "2026-11-04",
            pnl_sync.PNL_PERIOD_OVERRIDE_FIELD: "2026-10-31",
            pnl_sync.PNL_LINK_FIELD: ["recOct"],
        }
        return httpx.Response(200, json={"records": [{"id": "recSalary", "fields": fields}]})

    _mock_airtable(monkeypatch, handler)

    result = await pnl_sync.sync_monthly_pnl()

    assert result["transactions_linked"] == 0
    assert patches == []
