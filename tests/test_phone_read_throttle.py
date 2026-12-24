"""Synthetic GET responses. No contact, seller or Telegram operations."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest

from src.services.core.crm.phone_hunter import scanner


@pytest.mark.asyncio
@pytest.mark.parametrize("retry,attempts", [("35", 1), ("", 3), ("not-a-number", 1)])
async def test_unavailable_batch_does_not_become_missing_phones(monkeypatch, retry, attempts):
    crm = Mock(base_url="https://synthetic.invalid")
    get = Mock(return_value=SimpleNamespace(status_code=429, headers={"Retry-After": retry}))
    sleep = AsyncMock()
    monkeypatch.setattr(scanner.requests, "get", get)
    monkeypatch.setattr(scanner.asyncio, "sleep", sleep)
    with pytest.raises(RuntimeError, match="http_429"):
        await scanner._batch_fetch_contact_phones(crm, [10])
    assert get.call_count == attempts
    assert sleep.await_args_list == ([call(2), call(4)] if attempts == 3 else [])


@pytest.mark.asyncio
async def test_retry_same_batch_only_on_throttle(monkeypatch):
    crm = Mock(base_url="https://synthetic.invalid")
    get = Mock(side_effect=[
        SimpleNamespace(status_code=429, headers={"Retry-After": "6"}),
        SimpleNamespace(status_code=204),
    ])
    sleep = AsyncMock()
    monkeypatch.setattr(scanner.requests, "get", get)
    monkeypatch.setattr(scanner.asyncio, "sleep", sleep)
    assert await scanner._batch_fetch_contact_phones(crm, [42]) == {}
    assert get.call_count == 2
    assert get.call_args_list[0] == get.call_args_list[1]
    sleep.assert_awaited_once_with(6)
