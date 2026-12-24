"""amoCRM MCP server (streamable HTTP, bearer-secret auth).

Read tools plus write tools (see ``writes.py``): new leads go through
HunterWriter for dedup, every write is audit-logged, nothing deletes.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, List, Optional

from mcp.server.fastmcp import Context  # module level: FastMCP evaluates tool annotations

from src.private_identity import real_text
from src.services.core.amocrm_mcp.client import AmoReadError, ReadOnlyAmoClient
from src.services.core.amocrm_mcp.clients import allowed_origins
from src.services.core.amocrm_mcp import sellers
from src.services.core.amocrm_mcp.sellers import seller_resolver
from src.services.core.amocrm_mcp.oauth import BearerAuth  # noqa: F401  (re-export)
from src.services.core.amocrm_mcp.tools import register_read_tools, register_write_tools
from src.services.core.crm.amocrm.phone_format import normalize_amocrm_phone

PUBLIC_HOST = "oisha.jonbranding.uz"
_PIPELINE_TTL = 600.0
_COUNT_TTL = 300.0
_COUNT_PAGE_SIZE = 250
_COUNT_MAX_PAGES = 40  # 10 000 leads; stops a runaway scan
_STALE_SECONDS = 14 * 86400
_CLOSED_STATUSES = {142, 143}
_UNSORTED_CATEGORIES = {"sip", "mail", "forms", "chats"}


def _ts(value: Any) -> Optional[str]:
    if not value:
        return None
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.gmtime(int(value) + 5 * 3600))
    except (TypeError, ValueError):
        return None


def _custom_fields(entity: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for field in entity.get("custom_fields_values") or []:
        name = field.get("field_name") or field.get("field_code") or str(field.get("field_id"))
        values = [v.get("value") for v in field.get("values") or [] if v.get("value") not in (None, "")]
        if values:
            out[name] = values[0] if len(values) == 1 else values
    return out


class AmoCRMReadService:
    def __init__(self, client: ReadOnlyAmoClient) -> None:
        self.client = client
        self._pipelines: Optional[Dict[int, Dict[str, Any]]] = None
        self._pipelines_at = 0.0
        self._pipelines_lock = asyncio.Lock()
        self._count_cache: Dict[tuple, tuple] = {}

    async def pipelines(self) -> Dict[int, Dict[str, Any]]:
        if self._pipelines is not None and time.monotonic() - self._pipelines_at < _PIPELINE_TTL:
            return self._pipelines
        async with self._pipelines_lock:
            if self._pipelines is not None and time.monotonic() - self._pipelines_at < _PIPELINE_TTL:
                return self._pipelines
            data = await self.client.get("/api/v4/leads/pipelines")
            result: Dict[int, Dict[str, Any]] = {}
            for p in data.get("_embedded", {}).get("pipelines", []):
                statuses = {
                    int(s["id"]): s.get("name", "")
                    for s in p.get("_embedded", {}).get("statuses", [])
                }
                result[int(p["id"])] = {"name": p.get("name", ""), "statuses": statuses}
            self._pipelines, self._pipelines_at = result, time.monotonic()
            return result

    async def _lead_summary(self, lead: Dict[str, Any]) -> Dict[str, Any]:
        pipes = await self.pipelines()
        pipe = pipes.get(int(lead.get("pipeline_id") or 0), {})
        status = pipe.get("statuses", {}).get(int(lead.get("status_id") or 0))
        contacts = lead.get("_embedded", {}).get("contacts", []) or []
        return {
            "id": lead.get("id"),
            "name": lead.get("name"),
            "price": lead.get("price"),
            "pipeline": pipe.get("name") or lead.get("pipeline_id"),
            "status": status or lead.get("status_id"),
            "responsible_user_id": lead.get("responsible_user_id"),
            "created_at": _ts(lead.get("created_at")),
            "updated_at": _ts(lead.get("updated_at")),
            "closed_at": _ts(lead.get("closed_at")),
            "contact_ids": [c.get("id") for c in contacts],
        }

    async def list_pipelines(self) -> List[Dict[str, Any]]:
        pipes = await self.pipelines()
        return [
            {
                "id": pid,
                "name": p["name"],
                "statuses": [{"id": sid, "name": name} for sid, name in p["statuses"].items()],
            }
            for pid, p in pipes.items()
        ]

    async def search_leads(self, query: str = "", status_id: Optional[int] = None,
                           pipeline_id: Optional[int] = None, limit: int = 20) -> List[Dict[str, Any]]:
        params: List[tuple] = [("limit", max(1, min(int(limit), 50))), ("with", "contacts"),
                               ("order[updated_at]", "desc")]
        if query.strip():
            params.append(("query", query.strip()))
        # amoCRM status filter needs its pipeline; resolve it from the cache.
        pipeline_id = await self._resolve_pipeline(status_id, pipeline_id)
        if status_id and pipeline_id:
            params += [("filter[statuses][0][pipeline_id]", int(pipeline_id)),
                       ("filter[statuses][0][status_id]", int(status_id))]
        elif pipeline_id:
            params.append(("filter[pipeline_id]", int(pipeline_id)))
        data = await self.client.get("/api/v4/leads", params)
        return [await self._lead_summary(l) for l in data.get("_embedded", {}).get("leads", [])]

    async def _resolve_pipeline(self, status_id: Optional[int],
                                pipeline_id: Optional[int]) -> Optional[int]:
        if status_id and not pipeline_id:
            pipes = await self.pipelines()
            owners = [pid for pid, p in pipes.items() if int(status_id) in p["statuses"]]
            if not owners:
                raise AmoReadError("unknown status_id")
            return owners[0]
        return pipeline_id

    async def scan_leads(self, pipeline_id: Optional[int] = None, status_id: Optional[int] = None,
                         query: str = "") -> tuple:
        """All matching leads with tags, 250 per page, sequential. Returns (leads, truncated)."""
        pipeline_id = await self._resolve_pipeline(status_id, pipeline_id)
        base: List[tuple] = [("limit", _COUNT_PAGE_SIZE), ("with", "tags")]
        if query:
            base.append(("query", query))
        if status_id and pipeline_id:
            base += [("filter[statuses][0][pipeline_id]", int(pipeline_id)),
                     ("filter[statuses][0][status_id]", int(status_id))]
        elif pipeline_id:
            base.append(("filter[pipeline_id]", int(pipeline_id)))
        leads: List[Dict[str, Any]] = []
        for page in range(1, _COUNT_MAX_PAGES + 1):  # sequential, through the shared limiter
            data = await self.client.get("/api/v4/leads", base + [("page", page)])
            batch = data.get("_embedded", {}).get("leads", []) if data else []
            leads.extend(batch)
            if len(batch) < _COUNT_PAGE_SIZE:
                return leads, False
        return leads, True

    async def count_leads(self, pipeline_id: Optional[int] = None, status_id: Optional[int] = None,
                          query: str = "", group_by: Optional[str] = None) -> Dict[str, Any]:
        if group_by not in (None, "", "status", "seller"):
            raise AmoReadError("group_by must be 'status' or 'seller'")
        query = (query or "").strip()
        pipeline_id = await self._resolve_pipeline(status_id, pipeline_id)
        key = (pipeline_id, status_id, query, group_by or "")
        hit = self._count_cache.get(key)
        if hit and time.monotonic() - hit[0] < _COUNT_TTL:
            return hit[1]

        leads, truncated = await self.scan_leads(pipeline_id, status_id, query)
        pipes = await self.pipelines() if group_by == "status" else {}
        seller_of = seller_resolver(leads)
        now = time.time()

        def status_of(lead: Dict[str, Any]) -> str:
            sid = int(lead.get("status_id") or 0)
            pipe = pipes.get(int(lead.get("pipeline_id") or 0), {})
            return pipe.get("statuses", {}).get(sid) or str(sid)

        def bucket() -> Dict[str, Any]:
            return {"count": 0, "open": 0, "price_sum": 0, "stale_14d": 0}

        total = bucket()
        groups: Dict[str, Dict[str, Any]] = {}
        for lead in leads:
            targets = [total]
            if group_by == "seller":
                targets.append(groups.setdefault(seller_of(lead), bucket()))
            elif group_by == "status":
                targets.append(groups.setdefault(status_of(lead), bucket()))
            is_open = int(lead.get("status_id") or 0) not in _CLOSED_STATUSES
            stale = is_open and now - int(lead.get("updated_at") or 0) >= _STALE_SECONDS
            for b in targets:
                b["count"] += 1
                b["open"] += int(is_open)
                b["price_sum"] += int(lead.get("price") or 0)
                b["stale_14d"] += int(stale)

        result: Dict[str, Any] = {"total": total, "truncated": truncated}
        if group_by:
            result["group_by"] = group_by
            result["groups"] = dict(sorted(groups.items(), key=lambda kv: -kv[1]["count"]))
        self._count_cache[key] = (time.monotonic(), result)
        return result

    async def list_unsorted(self, category: str = "", limit: int = 50) -> List[Dict[str, Any]]:
        """Saralanmagan (Неразобранное) yozuvlari manbasi bilan: qaysi kanal (Instagram,
        Telegram, forma...) va qachon kelgani. Eng yangisi birinchi."""
        params: List[tuple] = [("limit", max(1, min(int(limit), 250))),
                               ("order[created_at]", "desc")]
        cat = category.strip().lower()
        if cat:
            if cat not in _UNSORTED_CATEGORIES:
                raise AmoReadError("category must be one of: " + ", ".join(sorted(_UNSORTED_CATEGORIES)))
            params.append(("filter[category][]", cat))
        data = await self.client.get("/api/v4/leads/unsorted", params)
        out = []
        for u in data.get("_embedded", {}).get("unsorted", []) or []:
            meta = u.get("metadata") or {}
            client = meta.get("client") or {}
            emb = u.get("_embedded") or {}
            out.append({
                "uid": u.get("uid"),
                "category": u.get("category"),
                "source_name": u.get("source_name"),
                "source_uid": u.get("source_uid"),
                "origin": meta.get("origin") or meta.get("service") or meta.get("form_name"),
                "from": client.get("name") or meta.get("from"),
                "created_at": _ts(u.get("created_at")),
                "lead_ids": [l.get("id") for l in emb.get("leads", []) or []],
                "contact_ids": [c.get("id") for c in emb.get("contacts", []) or []],
            })
        return out

    async def get_lead(self, lead_id: int) -> Dict[str, Any]:
        lead = await self.client.get(f"/api/v4/leads/{int(lead_id)}", {"with": "contacts"})
        summary = await self._lead_summary(lead)
        summary["fields"] = _custom_fields(lead)
        summary["tags"] = [t.get("name") for t in lead.get("_embedded", {}).get("tags", []) or []]
        return summary

    async def find_contact_by_phone(self, phone: str) -> List[Dict[str, Any]]:
        digits = "".join(ch for ch in normalize_amocrm_phone(phone) if ch.isdigit())
        if len(digits) < 7:
            raise AmoReadError("phone too short")
        tail = digits[-9:]
        out = []
        for page in range(1, 6):
            data = await self.client.get(
                "/api/v4/contacts",
                {"query": tail, "with": "leads", "limit": 50, "page": page},
            )
            batch = data.get("_embedded", {}).get("contacts", []) if data else []
            for c in batch:
                fields = _custom_fields(c)
                # amoCRM query is full-text; keep only contacts whose phone really ends with the tail.
                phone_values = []
                for f in c.get("custom_fields_values") or []:
                    if f.get("field_code") == "PHONE":
                        phone_values += [str(v.get("value") or "") for v in f.get("values") or []]
                if phone_values and not any(
                    "".join(ch for ch in p if ch.isdigit()).endswith(tail) for p in phone_values
                ):
                    continue
                out.append({
                    "id": c.get("id"),
                    "name": c.get("name"),
                    "phones": fields.get("Телефон") or fields.get("PHONE") or fields.get("Phone"),
                    "fields": fields,
                    "lead_ids": [l.get("id") for l in c.get("_embedded", {}).get("leads", []) or []],
                    "updated_at": _ts(c.get("updated_at")),
                })
            if len(batch) < 50:
                break
        return out

    async def get_lead_notes(self, lead_id: int, limit: int = 20) -> List[Dict[str, Any]]:
        data = await self.client.get(
            f"/api/v4/leads/{int(lead_id)}/notes",
            {"limit": max(1, min(int(limit), 50)), "order[updated_at]": "desc"},
        )
        notes = []
        for n in data.get("_embedded", {}).get("notes", []):
            params = n.get("params") or {}
            notes.append({
                "id": n.get("id"),
                "type": n.get("note_type"),
                "text": params.get("text") or params.get("service") or None,
                "call": {k: params.get(k) for k in ("duration", "phone", "call_status") if k in params} or None,
                "created_by": n.get("created_by"),
                "created_at": _ts(n.get("created_at")),
            })
        return notes

    async def get_lead_tasks(self, lead_id: int, include_completed: bool = False) -> List[Dict[str, Any]]:
        base: Dict[str, Any] = {
            "filter[entity_type]": "leads",
            "filter[entity_id]": int(lead_id),
            "limit": 50,
        }
        if not include_completed:
            base["filter[is_completed]"] = 0
        out = []
        for page in range(1, 11):
            data = await self.client.get("/api/v4/tasks", {**base, "page": page})
            batch = data.get("_embedded", {}).get("tasks", []) if data else []
            out.extend(
                {
                    "id": t.get("id"),
                    "text": t.get("text"),
                    "complete_till": _ts(t.get("complete_till")),
                    "is_completed": t.get("is_completed"),
                    "responsible_user_id": t.get("responsible_user_id"),
                    "result": (t.get("result") or {}).get("text"),
                }
                for t in batch
            )
            if len(batch) < 50:
                break
        return out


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
