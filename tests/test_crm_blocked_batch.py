"""Synthetic attribution scans. No live reads or events."""
from unittest.mock import AsyncMock, Mock

import pytest

from src.services.core.crm.amocrm.leads_query import AmoCRMLeadsQueryMixin
from src.services.core.marketing import attribution_sync as sync


@pytest.mark.asyncio
@pytest.mark.parametrize("statuses,expected", [
    ([403] * 99, 2), ([429] * 99, 1), ([401] * 99, 1),
    ([403, 404, 403, 403, 404], 4), ([404, 404, 404], 3),
])
async def test_bulk_reads_back_off_without_closing_pending_items(monkeypatch, statuses, expected):
    client = AmoCRMLeadsQueryMixin()
    client.access_token = "synthetic"
    client.base_url = "https://synthetic.invalid"
    client.refresh_token = Mock(return_value=False)
    client._request_with_auth = AsyncMock(side_effect=[Mock(status_code=s) for s in statuses])
    pending = [{"lead_id": i, "leadgen_id": str(i)} for i in range(1, len(statuses) + 1)]
    monkeypatch.setattr(sync, "pending_revenue_sync", lambda *_: pending)
    write, notify, delay = Mock(), AsyncMock(), AsyncMock()
    monkeypatch.setattr(sync, "update_revenue", write)
    monkeypatch.setattr(sync, "_notify_capi", notify)
    monkeypatch.setattr(sync.asyncio, "sleep", delay)
    result = await sync.sync_attribution_revenue(client)
    assert result.checked == result.failed == client._request_with_auth.await_count == expected
    assert delay.await_count == expected - 1
    write.assert_not_called()
    notify.assert_not_awaited()


@pytest.mark.asyncio
async def test_interactive_lead_read_keeps_existing_denial_behavior():
    client = AmoCRMLeadsQueryMixin()
    client.access_token = "synthetic"
    client.base_url = "https://synthetic.invalid"
    client._request_with_auth = AsyncMock(return_value=Mock(status_code=403))
    assert await client.get_lead(1) is None
