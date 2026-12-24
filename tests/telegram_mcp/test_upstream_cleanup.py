"""Offline MCP transport lifecycle checks. No HTTP or external sessions."""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import anyio
import pytest

from src.services.core.telegram_mcp import upstream

URL = "http://127.0.0.1:8765/mcp"
SID = "synthetic-private-session"
VERSION = "2025-06-18"


@pytest.fixture
def transport(monkeypatch):
    events = []
    state = SimpleNamespace(
        events=events, sid=SID, headers=None, init_error=False, delete_error=False,
        invoke=AsyncMock(return_value="result"),
    )

    class HTTP:
        def __init__(self, *, timeout, trust_env, follow_redirects, event_hooks):
            assert not follow_redirects and not trust_env
            state.hook = event_hooks["response"][0]

        async def __aenter__(self):
            events.append("open")
            return self

        async def __aexit__(self, *_):
            events.append("close")

        async def delete(self, url, *, headers, follow_redirects):
            events.append("delete")
            state.headers = headers
            assert not follow_redirects and url == URL
            if state.delete_error:
                raise ValueError(SID)
            return SimpleNamespace(status_code=200)

    @asynccontextmanager
    async def stream(url, *, http_client, terminate_on_close):
        assert url == URL and isinstance(http_client, HTTP) and not terminate_on_close
        try:
            yield object(), object(), lambda: state.sid
        finally:
            events.append("sse-end")

    class Session:
        def __init__(self, *_):
            self.call_tool = state.invoke

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            events.append("session-end")

        async def initialize(self):
            events.append("init")
            if state.init_error:
                raise RuntimeError("init failure")
            return SimpleNamespace(protocolVersion=VERSION)

        async def list_tools(self):
            return SimpleNamespace(tools=("a", "b"))

    async def pause(seconds):
        events.append(seconds)
        await anyio.lowlevel.checkpoint()

    monkeypatch.setattr("mcp.ClientSession", Session)
    monkeypatch.setattr("mcp.client.streamable_http.streamable_http_client", stream)
    monkeypatch.setattr("httpx.AsyncClient", HTTP)
    monkeypatch.setattr(anyio, "sleep", pause)
    return state


@pytest.mark.asyncio
@pytest.mark.parametrize("managed", [True, False])
async def test_ends_sse_before_terminating_session(transport, managed):
    client = upstream.UpstreamClient(URL)
    if managed:
        async with client:
            assert await client.list_tools() == ["a", "b"]
            assert await client.call_tool("read", {}) == "result"
            assert transport.events == ["open", "init"]
        await client.stop()
    else:
        assert await client.call_tool("read", {}) == "result"
    assert transport.events == ["open", "init", "session-end", "sse-end", 0.25, "delete", "close"]
    assert transport.headers == {
        "mcp-session-id": SID,
        "mcp-protocol-version": VERSION,
        "Accept": "application/json, text/event-stream",
    }
    with pytest.raises(RuntimeError, match="redirect"):
        await transport.hook(SimpleNamespace(is_redirect=True))


@pytest.mark.asyncio
async def test_no_delete_when_no_session_was_assigned(transport):
    transport.sid = None
    assert await upstream.UpstreamClient(URL).list_tools() == ["a", "b"]
    assert transport.events == ["open", "init", "session-end", "sse-end", "close"]


@pytest.mark.asyncio
async def test_failed_init_still_cleans_up_and_preserves_original_error(transport, caplog):
    transport.init_error = transport.delete_error = True
    with pytest.raises(RuntimeError, match="init failure"):
        await upstream.UpstreamClient(URL).start()
    assert transport.events[-4:] == ["sse-end", 0.25, "delete", "close"]
    assert "mcp-protocol-version" not in transport.headers
    assert "ValueError" in caplog.text and SID not in caplog.text


@pytest.mark.asyncio
async def test_cancelled_operation_still_closes_and_propagates(transport):
    with anyio.CancelScope() as outer:
        async def cancel(*args):
            outer.cancel()
            await anyio.lowlevel.checkpoint()

        transport.invoke.side_effect = cancel
        await upstream.UpstreamClient(URL).call_tool("read", {})
        pytest.fail("cancellation was swallowed")
    assert outer.cancelled_caught
    assert transport.events[-4:] == ["sse-end", 0.25, "delete", "close"]


@pytest.mark.asyncio
async def test_slow_delete_is_bounded(monkeypatch, caplog):
    monkeypatch.setattr(upstream, "_CLOSE_TIMEOUT", 0.01)
    monkeypatch.setattr(anyio, "sleep", AsyncMock())
    async def blocked(*args, **kwargs):
        await asyncio.Event().wait()

    http = SimpleNamespace(delete=blocked)
    await asyncio.wait_for(upstream._terminate(http, URL, SID, VERSION), timeout=1)
    assert "timed out" in caplog.text and SID not in caplog.text


@pytest.mark.parametrize("url", [
    "http://localhost:8765@outside.invalid/mcp", URL + "?target=invalid",
    URL + "#fragment", URL + "/other", URL.replace("8765", "0"), URL.replace("8765", "65536"),
    URL.replace("127.0.0.1", "outside.invalid"), URL.replace("127.0.0.1", "user@127.0.0.1"),
])
def test_rejects_external_or_dynamic_destinations(url):
    with pytest.raises(ValueError):
        upstream.UpstreamClient(url)
