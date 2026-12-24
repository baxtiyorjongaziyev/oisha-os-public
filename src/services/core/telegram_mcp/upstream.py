from __future__ import annotations

import asyncio
import logging
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any
from urllib.parse import urlsplit, urlunsplit


logger = logging.getLogger(__name__)
_CLOSE_TIMEOUT = 2.0


async def _reject_redirect(response: Any) -> None:
    # MCP follows some same-origin redirects independently of httpx.
    if response.is_redirect:
        raise RuntimeError("Telegram MCP upstream redirects are not allowed")


async def _terminate(http: Any, url: str, session_id: str, protocol: str | None) -> None:
    import anyio

    headers = {"mcp-session-id": session_id, "Accept": "application/json, text/event-stream"}
    if protocol:
        headers["mcp-protocol-version"] = protocol
    try:
        with anyio.move_on_after(_CLOSE_TIMEOUT, shield=True) as scope:
            # Let the upstream observe the closed SSE reader before removing its session.
            await anyio.sleep(0.25)
            response = await http.delete(url, headers=headers, follow_redirects=False)
            if response.status_code not in (200, 204, 405):
                logger.warning("Telegram MCP cleanup returned HTTP %d", response.status_code)
        if scope.cancel_called:
            logger.warning("Telegram MCP cleanup timed out")
    except Exception as exc:
        logger.warning("Telegram MCP cleanup failed (%s)", type(exc).__name__)


@asynccontextmanager
async def _upstream_session(url: str):
    import httpx
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from mcp.shared._httpx_utils import MCP_DEFAULT_SSE_READ_TIMEOUT, MCP_DEFAULT_TIMEOUT

    # Preserve the SDK timeouts, but never send a loopback request through an environment proxy.
    timeout = httpx.Timeout(MCP_DEFAULT_TIMEOUT, read=MCP_DEFAULT_SSE_READ_TIMEOUT)
    async with httpx.AsyncClient(
        timeout=timeout, trust_env=False, follow_redirects=False, event_hooks={"response": [_reject_redirect]},
    ) as http:
        session_id = protocol = None
        try:
            async with streamable_http_client(
                url, http_client=http, terminate_on_close=False,
            ) as (reader, writer, get_id):
                try:
                    async with ClientSession(reader, writer) as session:
                        initialized = await session.initialize()
                        protocol = getattr(initialized, "protocolVersion", None)
                        yield session
                finally:
                    if get_id is not None:
                        session_id = get_id()
        finally:
            if session_id:
                await _terminate(http, url, session_id, protocol)


class UpstreamClient:
    """Small lifecycle wrapper around a Streamable HTTP MCP server."""

    def __init__(self, url: str):
        # The unencrypted transport ends at the local MCP daemon. No other host is allowed.
        endpoint = urlsplit(url)
        host = endpoint.hostname
        if (endpoint.scheme != "http" or host not in {"127.0.0.1", "localhost"}
                or not endpoint.port or endpoint.path not in {"/mcp", "/mcp/"}):
            raise ValueError("Telegram MCP upstream must use a loopback URL")
        canonical = urlunsplit((endpoint.scheme, f"{host}:{endpoint.port}", endpoint.path, "", ""))
        if canonical != url:
            raise ValueError("Telegram MCP upstream must use a loopback URL")
        self.url = canonical
        self._stack: AsyncExitStack | None = None
        self._session: Any = None
        self._lifecycle_lock = asyncio.Lock()

    async def start(self) -> "UpstreamClient":
        async with self._lifecycle_lock:
            if self._session is not None:
                return self
            stack = AsyncExitStack()
            try:
                session = await stack.enter_async_context(_upstream_session(self.url))
            except BaseException:
                await stack.aclose()
                raise
            self._stack = stack
            self._session = session
            return self

    async def stop(self) -> None:
        async with self._lifecycle_lock:
            stack, self._stack, self._session = self._stack, None, None
            if stack is not None:
                await stack.aclose()

    async def list_tools(self) -> list[Any]:
        if self._session is not None:
            response = await self._session.list_tools()
            return list(response.tools)
        return await self._one_shot("list_tools")

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        if self._session is None:
            return await self._one_shot("call_tool", name, arguments)
        return await self._session.call_tool(name, arguments)

    async def _one_shot(self, operation: str, *args: Any) -> Any:
        """Use a task-local session for AdminBot approval callbacks."""
        async with _upstream_session(self.url) as session:
            if operation == "list_tools":
                response = await session.list_tools()
                return list(response.tools)
            return await session.call_tool(args[0], args[1])

    async def __aenter__(self) -> "UpstreamClient":
        return await self.start()

    async def __aexit__(self, *_: Any) -> None:
        await self.stop()
