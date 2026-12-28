"""Read-only amoCRM query service used by the amoCRM MCP server."""

from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, List, Optional

from src.services.core.amocrm_mcp.client import AmoReadError, ReadOnlyAmoClient
from src.services.core.amocrm_mcp.sellers import seller_resolver
from src.services.core.crm.amocrm.phone_format import normalize_amocrm_phone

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
