"""amoCRM MCP server (streamable HTTP, bearer-secret auth).

Read tools plus write tools (see ``writes.py``): new leads go through
HunterWriter for dedup, every write is audit-logged, nothing deletes.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from mcp.server.fastmcp import Context  # noqa: F401  # module level: FastMCP evaluates tool annotations

from src.private_identity import real_text
from src.services.core.amocrm_mcp import sellers
from src.services.core.amocrm_mcp.client import AmoReadError, ReadOnlyAmoClient
from src.services.core.amocrm_mcp.clients import allowed_origins
from src.services.core.amocrm_mcp.oauth import BearerAuth  # noqa: F401  (re-export)
from src.services.core.amocrm_mcp.read_service import (  # noqa: F401  (re-exports)
    AmoCRMReadService,
    _CLOSED_STATUSES,
    _COUNT_MAX_PAGES,
    _COUNT_PAGE_SIZE,
    _COUNT_TTL,
    _PIPELINE_TTL,
    _STALE_SECONDS,
    _UNSORTED_CATEGORIES,
    _custom_fields,
    _ts,
)
from src.services.core.amocrm_mcp.tools import register_read_tools, register_write_tools

PUBLIC_HOST = "oisha.jonbranding.uz"


def _actor(ctx: Any) -> Dict[str, Any]:
    """Who made the call, for the audit log (one shared secret, so record the channel)."""
    actor: Dict[str, Any] = {"actor": "mcp"}
    try:
        request = ctx.request_context.request
        headers = request.headers
        actor["auth"] = request.scope.get("oisha_auth")
        token = getattr(request.scope.get("user"), "access_token", None)
        if token is not None:
            actor["oauth_client"] = token.client_id
        actor["ip"] = (headers.get("x-forwarded-for") or "").split(",")[0].strip() or None
        actor["user_agent"] = (headers.get("user-agent") or "")[:120] or None
    except Exception:
        pass
    try:
        info = ctx.session.client_params.clientInfo
        actor["client"] = f"{info.name}/{info.version}"
    except Exception:
        pass
    return actor


def build_mcp(service: AmoCRMReadService, writer: Optional[Any] = None,
              oauth: Optional[Any] = None, *, portable: bool = False) -> Any:
    from mcp.server.fastmcp import FastMCP
    from mcp.server.transport_security import TransportSecuritySettings

    auth_kwargs: Dict[str, Any] = {}
    if oauth is not None:
        from src.services.core.amocrm_mcp.oauth import auth_settings

        auth_kwargs = {"auth_server_provider": oauth, "auth": auth_settings(oauth)}

    if portable and oauth is None:
        raise RuntimeError("Portable amoCRM MCP requires OAuth")
    approval = None
    if portable and writer is not None:
        from src.services.core.amocrm_mcp.portable import CRMApprovals

        approval = CRMApprovals(oauth)

    class PortableCRM(FastMCP):
        async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
            from mcp.server.auth.middleware.auth_context import get_access_token
            from src.services.core.amocrm_mcp.portable import APPLY, READS, WRITES

            token = get_access_token()
            if token is None or not token.client_id or token.client_id == "static-secret":
                raise PermissionError("A client-specific OAuth grant is required")
            if name in READS:
                return await super().call_tool(name, arguments)
            if approval is not None and name in WRITES:
                return approval.request(token.client_id, name, arguments)
            if approval is not None and name == APPLY:
                if set(arguments) != {"operation_id"} or not isinstance(arguments["operation_id"], str):
                    raise ValueError("An exact operation_id is required")
                action = approval.claim(token.client_id, arguments["operation_id"])
                if action is None:
                    return {"status": "not_approved_or_expired"}
                return await super().call_tool(action["name"], action["arguments"])
            raise PermissionError("This tool is not permitted")

    mcp = (PortableCRM if portable else FastMCP)(
        "oisha-amocrm",
        instructions=(
            real_text("Access to the Jon Branding amoCRM (jonbranding): read leads, contacts, "
            "notes and tasks, and write them (create/update leads and contacts, add "
            "notes, add/complete tasks, give a lead to a seller). A lead's seller is the "
            "\"Sotuvchi\" field or a tag with the seller's name (Tetamura, Sigmona, "
            "Omeganzerin). Write tools change real CRM data: confirm the "
            "exact change with the user before calling one. There is no delete tool. "
            "New leads are deduplicated by phone/Telegram username. Every write is "
            "audit-logged. Times are Asia/Tashkent.")
        ),
        stateless_http=True,
        json_response=True,
        streamable_http_path="/mcp",
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=[PUBLIC_HOST, "127.0.0.1:*", "localhost:*"],
            allowed_origins=(allowed_origins(PUBLIC_HOST)
                             + list(getattr(oauth, "extra_origins", []))),
        ),
        **auth_kwargs,
    )
    if oauth is not None:
        from src.services.core.amocrm_mcp.oauth import register_routes

        register_routes(mcp, oauth)
    if approval is not None:
        approval.attach(mcp)

        @mcp.tool()
        async def apply_approved_crm_change(operation_id: str) -> Any:
            """Apply a previously owner-approved exact change once. Never retry an uncertain result."""
            # PortableCRM handles this tool before dispatching decorated tools.
            raise RuntimeError("Portable approval handler unavailable")

    async def _run(coro):
        try:
            return await coro
        except AmoReadError as exc:
            return {"error": str(exc)}

    register_read_tools(mcp, service, _run)
    sellers.register(mcp, service, writer, _run, _actor)
    if writer is None:
        return mcp

    async def _w(coro):
        try:
            return await coro
        except AmoReadError as exc:
            return {"error": str(exc)}

    register_write_tools(mcp, writer, _w, _actor)
    return mcp


def build_app(secret: str, service: Optional[AmoCRMReadService] = None,
              writer: Optional[Any] = None, oauth: Optional[Any] = None, *,
              read_only: bool = False, portable: bool = False) -> Any:
    """Without ``oauth`` only the static secret opens the server (BearerAuth).

    With ``oauth`` the MCP SDK enforces OAuth on /mcp; the static secret is
    accepted as a bearer token by the provider and via the /k/<secret>/mcp path.
    """
    if service is None:
        from src.services.core.amocrm_mcp.writes import AmoCRMWriteService

        client = ReadOnlyAmoClient()
        service = AmoCRMReadService(client)
        writer = writer or AmoCRMWriteService(client)
    app = build_mcp(service, None if read_only else writer, oauth, portable=portable).streamable_http_app()
    if oauth is None:
        return BearerAuth(app, secret)
    from src.services.core.amocrm_mcp.oauth import SecretPath

    return SecretPath(app, secret)
