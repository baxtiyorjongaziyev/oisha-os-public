"""Seller ("Sotuvchi") helpers and tools for the amoCRM MCP server.

In this amoCRM a lead's seller is either the "Sotuvchi" select field or a tag
equal to the seller's name (Tetamura, Sigmona, Omeganzerin). Both are read
here, with the shared roster from ``stage_sla`` / ``seller_ownership`` so the
MCP and Oisha's own reports agree on who owns a lead.

Tools: list_leads_by_seller, list_users, list_lead_fields (read) and
set_seller (write: field + name tag). Nothing deletes a lead; set_seller only
removes other sellers' name tags from the same lead.
"""

from __future__ import annotations

import time
from typing import Any, Dict, Iterable, List, Optional

from mcp.server.fastmcp import Context  # module level: FastMCP evaluates tool annotations

from src.services.call_analytics.seller_ownership import SELLER_ENUMS, SELLER_FIELD_ID
from src.services.core.amocrm_mcp.client import AmoReadError
from src.services.core.crm.stage_sla import SELLER_NAMES, _FIELD_TO_SLUG

SELLER_FIELD = "Sotuvchi"
UNASSIGNED = "belgilanmagan"
CLOSED_STATUSES = {142, 143}
STALE_SECONDS = 14 * 86400
_MAX_LIST = 100


def _canonical(name: str, extra: Dict[str, str]) -> Optional[str]:
    key = name.strip().lower()
    slug = _FIELD_TO_SLUG.get(key)
    if slug:
        return SELLER_NAMES[slug]
    return extra.get(key)


def _field_value(lead: Dict[str, Any]) -> Optional[str]:
    for field in lead.get("custom_fields_values") or []:
        if field.get("field_name") == SELLER_FIELD or field.get("field_id") == SELLER_FIELD_ID:
            for v in field.get("values") or []:
                value = v.get("value")
                if isinstance(value, str) and value.strip():
                    return value.strip()
    return None


def _tag_names(lead: Dict[str, Any]) -> List[str]:
    return [str(t.get("name") or "").strip()
            for t in lead.get("_embedded", {}).get("tags", []) or [] if t.get("name")]


def seller_resolver(leads: Iterable[Dict[str, Any]]):
    """Return ``seller_of(lead)``: field value, else a tag naming a seller, else UNASSIGNED.

    Known sellers = the shared roster plus any other value seen in the field.
    """
    extra = {v.lower(): v for v in (_field_value(l) for l in leads) if v}

    def seller_of(lead: Dict[str, Any]) -> str:
        value = _field_value(lead)
        if value:
            return _canonical(value, extra) or value
        for tag in _tag_names(lead):
            found = _canonical(tag, extra)
            if found:
                return found
        return UNASSIGNED

    return seller_of


def _seller_slug(seller: str) -> str:
    slug = _FIELD_TO_SLUG.get(seller.strip().lower())
    if not slug:
        known = ", ".join(SELLER_NAMES.values())
        raise AmoReadError(f"unknown seller; known: {known}")
    return slug


async def list_leads_by_seller(service: Any, seller: str, pipeline_id: Optional[int] = None,
                               status_id: Optional[int] = None, open_only: bool = True,
                               limit: int = 50) -> Dict[str, Any]:
    """Leads of one seller, or of nobody when ``seller`` is "belgilanmagan"."""
    wanted = seller.strip()
    if not wanted:
        raise AmoReadError("seller is required")
    leads, truncated = await service.scan_leads(pipeline_id, status_id)
    seller_of = seller_resolver(leads)
    pipes = await service.pipelines()
    now = time.time()
    matched = []
    for lead in leads:
        is_open = int(lead.get("status_id") or 0) not in CLOSED_STATUSES
        if open_only and not is_open:
            continue
        if seller_of(lead).lower() != wanted.lower():
            continue
        pipe = pipes.get(int(lead.get("pipeline_id") or 0), {})
        matched.append({
            "id": lead.get("id"),
            "name": lead.get("name"),
            "status": pipe.get("statuses", {}).get(int(lead.get("status_id") or 0))
            or lead.get("status_id"),
            "tags": _tag_names(lead),
            "updated_at": lead.get("updated_at"),
            "stale_14d": is_open and now - int(lead.get("updated_at") or 0) >= STALE_SECONDS,
        })
    matched.sort(key=lambda l: int(l["updated_at"] or 0))  # oldest contact first
    cap = max(1, min(int(limit), _MAX_LIST))
    return {"seller": wanted, "matched": len(matched), "truncated_scan": truncated,
            "leads": matched[:cap]}


async def list_users(client: Any) -> List[Dict[str, Any]]:
    data = await client.get("/api/v4/users", {"limit": 250})
    return [{"id": u.get("id"), "name": u.get("name")}
            for u in data.get("_embedded", {}).get("users", [])]


async def list_lead_fields(client: Any) -> List[Dict[str, Any]]:
    data = await client.get("/api/v4/leads/custom_fields", {"limit": 250})
    return [{
        "id": f.get("id"),
        "name": f.get("name"),
        "type": f.get("type"),
        "enums": [{"id": e.get("id"), "value": e.get("value")} for e in f.get("enums") or []]
        or None,
    } for f in data.get("_embedded", {}).get("custom_fields", [])]


async def set_seller(writer: Any, actor: Dict[str, Any], lead_id: int, seller: str,
                     replace_other_tags: bool = True) -> Dict[str, Any]:
    """Set the "Sotuvchi" field and the seller's name tag on one lead."""
    slug = _seller_slug(seller)
    name = SELLER_NAMES[slug]
    lead = await writer.client.get(f"/api/v4/leads/{int(lead_id)}")
    other_names = {n.lower() for s, n in SELLER_NAMES.items() if s != slug}
    other_names |= {alias for alias, s in _FIELD_TO_SLUG.items() if s != slug}
    remove = [t for t in _tag_names(lead) if t.lower() in other_names] if replace_other_tags else []
    return await writer.update_lead(
        actor, lead_id,
        custom_fields={SELLER_FIELD_ID: {"enum_id": SELLER_ENUMS[slug]}},
        add_tags=[name], remove_tags=remove or None)


def register(mcp: Any, service: Any, writer: Optional[Any], run: Any, actor_of: Any) -> None:
    """Add the seller tools to ``mcp``. ``run`` maps AmoReadError to {"error": ...}."""
    @mcp.tool(name="list_leads_by_seller")
    async def _by_seller(seller: str, pipeline_id: Optional[int] = None,
                         status_id: Optional[int] = None, open_only: bool = True,
                         limit: int = 50) -> Any:
        """List leads of one seller (Tetamura, Sigmona, Omeganzerin) or of nobody
        (seller="belgilanmagan"). Seller = "Sotuvchi" field, else a tag with the
        seller's name. Open leads only by default; oldest update first, max 100."""
        return await run(list_leads_by_seller(service, seller, pipeline_id, status_id,
                                              open_only, limit))

    @mcp.tool(name="list_users")
    async def _users() -> Any:
        """amoCRM users (id, name), for responsible_user_id."""
        return await run(list_users(service.client))

    @mcp.tool(name="list_lead_fields")
    async def _fields() -> Any:
        """Lead custom fields: id, name, type and select options (enums). Use the
        ids as keys of custom_fields in update_lead."""
        return await run(list_lead_fields(service.client))

    if writer is None:
        return

    @mcp.tool(name="set_lead_seller")
    async def _set_seller(ctx: Context, lead_id: int, seller: str,
                          replace_other_tags: bool = True) -> Any:
        """WRITE. Give a lead to a seller: sets the "Sotuvchi" field and adds the
        seller's name as a tag; other sellers' name tags on this lead are removed
        unless replace_other_tags is false. Confirm with the user first."""
        return await run(set_seller(writer, actor_of(ctx), lead_id, seller, replace_other_tags))
