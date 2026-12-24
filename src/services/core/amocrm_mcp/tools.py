"""MCP tool registrations for amoCRM read and write operations."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from mcp.server.fastmcp import Context  # module level: FastMCP evaluates tool annotations

from src.services.core.amocrm_mcp import analytics


def register_read_tools(mcp: Any, service: Any, _run: Any) -> None:
    """Register read-only amoCRM tools on the FastMCP instance."""

    @mcp.tool()
    async def list_pipelines() -> Any:
        """List amoCRM pipelines (voronkalar) with their status ids and names."""
        return await _run(service.list_pipelines())

    @mcp.tool()
    async def search_leads(query: str = "", status_id: Optional[int] = None,
                           pipeline_id: Optional[int] = None, limit: int = 20) -> Any:
        """Search leads by free text (name, phone, email) and/or pipeline/status. Newest first, max 50."""
        return await _run(service.search_leads(query, status_id, pipeline_id, limit))

    @mcp.tool()
    async def count_leads(pipeline_id: Optional[int] = None, status_id: Optional[int] = None,
                          query: str = "", group_by: Optional[str] = None) -> Any:
        """Count ALL matching leads (no 50 cap): totals plus optional groups.

        group_by: "status" or "seller" (seller = "Sotuvchi" field, else a tag equal
        to a known seller name, else "belgilanmagan"). Each bucket has count, open
        (not won/lost), price_sum and stale_14d (open, not updated for 14+ days).
        Returns numbers only, no lead list. Cached for 5 minutes.
        """
        return await _run(service.count_leads(pipeline_id, status_id, query, group_by))

    @mcp.tool()
    async def analyze_leads(days: int = 30, date_field: str = "created",
                            group_by: str = "seller", pipeline_id: Optional[int] = None,
                            status_id: Optional[int] = None, query: str = "") -> Any:
        """Report in ONE call: leads whose created/updated/closed time is in the last N days.

        Use this instead of paging search_leads for any count, trend or per-seller
        question ("last 30 days by seller", "won this month", "new leads per week").
        days: 1..366. date_field: "created", "updated" or "closed". group_by:
        "seller", "status", "pipeline", "day", "week", "month" or "none". Each bucket
        has count, open, won, lost, price_sum, won_sum (UZS) and stale_14d (open, not
        updated for 14+ days); won_pct is for the total. Numbers only, no lead list.
        Dates are Asia/Tashkent. Cached for 5 minutes.
        """
        return await _run(analytics.analyze_leads(service, days, date_field, group_by,
                                                  pipeline_id, status_id, query))

    @mcp.tool()
    async def list_unsorted(category: str = "", limit: int = 50) -> Any:
        """Unsorted (Неразобранное) inbox entries with their source: channel name
        (e.g. Instagram, Telegram), category (chats, forms, sip, mail), sender name,
        time and linked lead/contact ids. Newest first, max 250. category filters."""
        return await _run(service.list_unsorted(category, limit))

    @mcp.tool()
    async def get_lead(lead_id: int) -> Any:
        """Get one lead with pipeline, status, custom fields, tags and contact ids."""
        return await _run(service.get_lead(lead_id))

    @mcp.tool()
    async def find_contact_by_phone(phone: str) -> Any:
        """Find contacts by phone number (matched on the last 9 digits) with their lead ids."""
        return await _run(service.find_contact_by_phone(phone))

    @mcp.tool()
    async def get_lead_notes(lead_id: int, limit: int = 20) -> Any:
        """Latest notes on a lead (text notes, call notes, system notes). Max 50."""
        return await _run(service.get_lead_notes(lead_id, limit))

    @mcp.tool()
    async def get_lead_tasks(lead_id: int, include_completed: bool = False) -> Any:
        """Tasks on a lead; open tasks only unless include_completed is true."""
        return await _run(service.get_lead_tasks(lead_id, include_completed))


def _register_lead_writes(mcp: Any, writer: Any, _w: Any, _actor: Any) -> None:
    @mcp.tool()
    async def create_lead(ctx: Context, name: str, phone: Optional[str] = None,
                          telegram_username: Optional[str] = None, note: str = "",
                          custom_fields: Optional[Dict[str, Any]] = None) -> Any:
        """WRITE. Create a lead in Sotuv / Yangi via HunterWriter (dedup).

        Needs phone or telegram_username. If an active lead for that person exists,
        no new lead is opened: the note is added to the existing lead (state
        "duplicate"). custom_fields: {field_id: value}.
        """
        return await _w(writer.create_lead(_actor(ctx), name, phone, telegram_username,
                                           note, custom_fields))

    @mcp.tool()
    async def update_lead(ctx: Context, lead_id: int, name: Optional[str] = None,
                          status_id: Optional[int] = None, pipeline_id: Optional[int] = None,
                          responsible_user_id: Optional[int] = None, price: Optional[int] = None,
                          custom_fields: Optional[Dict[str, Any]] = None,
                          add_tags: Optional[List[str]] = None,
                          remove_tags: Optional[List[str]] = None) -> Any:
        """WRITE. Update a lead: name, status/pipeline, responsible user, price (UZS),
        custom fields ({field_id: value}; for a select field {field_id: {"enum_id": id}},
        see list_lead_fields), tags to add and tags to remove. Only given fields change."""
        return await _w(writer.update_lead(
            _actor(ctx), lead_id, name=name, status_id=status_id, pipeline_id=pipeline_id,
            responsible_user_id=responsible_user_id, price=price,
            custom_fields=custom_fields, add_tags=add_tags, remove_tags=remove_tags))


def _register_entity_writes(mcp: Any, writer: Any, _w: Any, _actor: Any) -> None:
    @mcp.tool()
    async def create_contact(ctx: Context, name: str, phone: Optional[str] = None,
                             custom_fields: Optional[Dict[str, Any]] = None,
                             responsible_user_id: Optional[int] = None) -> Any:
        """WRITE. Create a contact. If a contact with this phone exists, returns it instead."""
        return await _w(writer.create_contact(_actor(ctx), name, phone, custom_fields,
                                              responsible_user_id))

    @mcp.tool()
    async def update_contact(ctx: Context, contact_id: int, name: Optional[str] = None,
                             phone: Optional[str] = None,
                             custom_fields: Optional[Dict[str, Any]] = None,
                             responsible_user_id: Optional[int] = None) -> Any:
        """WRITE. Update a contact. Note: passing phone replaces the contact's phone list."""
        return await _w(writer.update_contact(
            _actor(ctx), contact_id, name=name, phone=phone, custom_fields=custom_fields,
            responsible_user_id=responsible_user_id))

    @mcp.tool()
    async def add_note(ctx: Context, entity_id: int, text: str,
                       entity_type: str = "leads") -> Any:
        """WRITE. Add a text note to a lead (entity_type "leads") or contact ("contacts")."""
        return await _w(writer.add_note(_actor(ctx), entity_type, entity_id, text))

    @mcp.tool()
    async def add_task(ctx: Context, lead_id: int, text: str, complete_till: int,
                       responsible_user_id: Optional[int] = None) -> Any:
        """WRITE. Add a follow-up task to a lead. complete_till: unix timestamp (future)."""
        return await _w(writer.add_task(_actor(ctx), lead_id, text, complete_till,
                                        responsible_user_id))

    @mcp.tool()
    async def complete_task(ctx: Context, task_id: int, result_text: str = "") -> Any:
        """WRITE. Mark a task as done, with an optional result text."""
        return await _w(writer.complete_task(_actor(ctx), task_id, result_text))


def register_write_tools(mcp: Any, writer: Any, _w: Any, _actor: Any) -> None:
    """Register write amoCRM tools on the FastMCP instance."""
    _register_lead_writes(mcp, writer, _w, _actor)
    _register_entity_writes(mcp, writer, _w, _actor)
