"""Write tools for the amoCRM MCP server.

- New leads go through HunterWriter (dedup by phone/username, reuses an active
  lead instead of opening a duplicate). It is never bypassed here.
- Updates, contacts, notes and tasks use allowlisted POST/PATCH calls through
  the rate-limited client. Nothing deletes.
- Every write attempt (success or failure) is appended to an audit log.
"""

from __future__ import annotations

import json
import os
import threading
import time
from typing import Any, Callable, Dict, List, Optional

from src.services.core.amocrm_mcp.client import AmoReadError, ReadOnlyAmoClient

AUDIT_PATH = os.getenv("AMOCRM_MCP_AUDIT_LOG", "data/amocrm_mcp_audit.jsonl")
MCP_SOURCE = "claude_mcp"
_audit_lock = threading.Lock()


def audit(entry: Dict[str, Any], path: Optional[str] = None) -> None:
    line = json.dumps({"ts": int(time.time()), **entry}, ensure_ascii=False, default=str)
    target = path or AUDIT_PATH
    with _audit_lock:
        os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
        with open(target, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")


def _tags(names: Optional[List[str]]) -> Optional[List[Dict[str, str]]]:
    if not names:
        return None
    return [{"name": str(n).strip()} for n in names if str(n).strip()]


def _fields(fields: Optional[Dict[str, Any]]) -> Optional[List[Dict[str, Any]]]:
    """``{field_id: value | [values]}`` -> amoCRM custom_fields_values."""
    if not fields:
        return None
    out = []
    for fid, value in fields.items():
        values = value if isinstance(value, list) else [value]
        # A dict is passed through as-is, e.g. {"enum_id": 123} for a select field.
        out.append({"field_id": int(fid),
                    "values": [v if isinstance(v, dict) else {"value": v} for v in values]})
    return out


def _phone_field(phone: Optional[str]) -> List[Dict[str, Any]]:
    if not phone:
        return []
    return [{"field_code": "PHONE", "values": [{"value": phone, "enum_code": "WORK"}]}]


def _compact(d: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in d.items() if v is not None}


class AmoCRMWriteService:
    def __init__(self, client: ReadOnlyAmoClient,
                 hunter_factory: Optional[Callable[[], Any]] = None,
                 audit_fn: Callable[[Dict[str, Any]], None] = audit) -> None:
        self.client = client
        self._hunter_factory = hunter_factory
        self._audit = audit_fn

    def _hunter(self) -> Any:
        if self._hunter_factory is not None:
            return self._hunter_factory()
        from src.database_pool import db_pool
        from src.services.core.leads.hunter import HunterWriter

        return HunterWriter(self.client.amo, db_pool)

    async def _logged(self, actor: Dict[str, Any], tool: str, args: Dict[str, Any], coro) -> Any:
        try:
            result = await coro
        except AmoReadError as exc:
            self._audit({**actor, "tool": tool, "args": args, "ok": False, "error": str(exc)})
            raise
        except Exception as exc:
            self._audit({**actor, "tool": tool, "args": args, "ok": False,
                         "error": type(exc).__name__})
            raise AmoReadError(f"write failed ({type(exc).__name__})") from exc
        self._audit({**actor, "tool": tool, "args": args, "ok": True, "result": result})
        return result

    # ---- leads -------------------------------------------------------------
    async def create_lead(self, actor: Dict[str, Any], name: str, phone: Optional[str] = None,
                          telegram_username: Optional[str] = None, note: str = "",
                          custom_fields: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        args = {"name": name, "phone": phone, "telegram_username": telegram_username,
                "note": note, "custom_fields": custom_fields}

        async def run():
            from src.services.core.leads.hunter import INBOUND, Candidate

            result = await self._hunter().submit(Candidate(
                source=MCP_SOURCE, kind=INBOUND, name=name, phone=phone,
                username=telegram_username, note=note,
                custom_fields=_fields(custom_fields),
            ))
            out = {"ok": result.ok, "state": result.state, "lead_id": result.lead_id,
                   "error": result.error}
            if result.state == "duplicate":
                out["hint"] = "active lead already existed; a note was added to it instead"
            return out

        return await self._logged(actor, "create_lead", args, run())

    async def update_lead(self, actor: Dict[str, Any], lead_id: int, *,
                          name: Optional[str] = None, status_id: Optional[int] = None,
                          pipeline_id: Optional[int] = None,
                          responsible_user_id: Optional[int] = None,
                          price: Optional[int] = None,
                          custom_fields: Optional[Dict[str, Any]] = None,
                          add_tags: Optional[List[str]] = None,
                          remove_tags: Optional[List[str]] = None) -> Dict[str, Any]:
        body = _compact({
            "name": name, "status_id": status_id, "pipeline_id": pipeline_id,
            "responsible_user_id": responsible_user_id, "price": price,
            "custom_fields_values": _fields(custom_fields),
        })
        if add_tags:
            body["tags_to_add"] = _tags(add_tags)
        if remove_tags:
            body["tags_to_delete"] = _tags(remove_tags)
        if not body:
            raise AmoReadError("nothing to update")
        args = {"lead_id": lead_id, **body}

        async def run():
            data = await self.client.write("PATCH", f"/api/v4/leads/{int(lead_id)}", body)
            return {"lead_id": data.get("id", int(lead_id)), "updated_at": data.get("updated_at")}

        return await self._logged(actor, "update_lead", args, run())

    # ---- contacts ----------------------------------------------------------
    async def create_contact(self, actor: Dict[str, Any], name: str, phone: Optional[str] = None,
                             custom_fields: Optional[Dict[str, Any]] = None,
                             responsible_user_id: Optional[int] = None) -> Dict[str, Any]:
        cf = _phone_field(phone) + (_fields(custom_fields) or [])
        body = [_compact({"name": name, "responsible_user_id": responsible_user_id,
                          "custom_fields_values": cf or None})]
        args = {"name": name, "phone": phone, "custom_fields": custom_fields}

        async def run():
            if phone:
                from src.services.core.amocrm_mcp.server import AmoCRMReadService

                existing = await AmoCRMReadService(self.client).find_contact_by_phone(phone)
                if existing:
                    return {"created": False, "contact_id": existing[0]["id"],
                            "hint": "contact with this phone already exists"}
            data = await self.client.write("POST", "/api/v4/contacts", body)
            created = data.get("_embedded", {}).get("contacts", [{}])[0]
            return {"created": True, "contact_id": created.get("id")}

        return await self._logged(actor, "create_contact", args, run())

    async def update_contact(self, actor: Dict[str, Any], contact_id: int, *,
                             name: Optional[str] = None, phone: Optional[str] = None,
                             custom_fields: Optional[Dict[str, Any]] = None,
                             responsible_user_id: Optional[int] = None) -> Dict[str, Any]:
        cf = _phone_field(phone) + (_fields(custom_fields) or [])
        body = _compact({"name": name, "responsible_user_id": responsible_user_id,
                         "custom_fields_values": cf or None})
        if not body:
            raise AmoReadError("nothing to update")
        args = {"contact_id": contact_id, **body}

        async def run():
            data = await self.client.write("PATCH", f"/api/v4/contacts/{int(contact_id)}", body)
            return {"contact_id": data.get("id", int(contact_id))}

        return await self._logged(actor, "update_contact", args, run())

    # ---- notes & tasks -----------------------------------------------------
    async def add_note(self, actor: Dict[str, Any], entity_type: str, entity_id: int,
                       text: str) -> Dict[str, Any]:
        if entity_type not in ("leads", "contacts"):
            raise AmoReadError("entity_type must be leads or contacts")
        if not text.strip():
            raise AmoReadError("empty note")
        body = [{"note_type": "common", "params": {"text": text.strip()}}]
        args = {"entity_type": entity_type, "entity_id": entity_id, "text": text}

        async def run():
            data = await self.client.write(
                "POST", f"/api/v4/{entity_type}/{int(entity_id)}/notes", body)
            note = data.get("_embedded", {}).get("notes", [{}])[0]
            return {"note_id": note.get("id")}

        return await self._logged(actor, "add_note", args, run())

    async def add_task(self, actor: Dict[str, Any], lead_id: int, text: str,
                       complete_till: int, responsible_user_id: Optional[int] = None) -> Dict[str, Any]:
        if int(complete_till) < int(time.time()) - 60:
            raise AmoReadError("complete_till is in the past")
        body = [_compact({"entity_type": "leads", "entity_id": int(lead_id), "text": text,
                          "complete_till": int(complete_till), "task_type_id": 1,
                          "responsible_user_id": responsible_user_id})]
        args = {"lead_id": lead_id, "text": text, "complete_till": complete_till,
                "responsible_user_id": responsible_user_id}

        async def run():
            data = await self.client.write("POST", "/api/v4/tasks", body)
            task = data.get("_embedded", {}).get("tasks", [{}])[0]
            return {"task_id": task.get("id")}

        return await self._logged(actor, "add_task", args, run())

    async def complete_task(self, actor: Dict[str, Any], task_id: int,
                            result_text: str = "") -> Dict[str, Any]:
        body: Dict[str, Any] = {"is_completed": True}
        if result_text.strip():
            body["result"] = {"text": result_text.strip()}
        args = {"task_id": task_id, "result_text": result_text}

        async def run():
            data = await self.client.write("PATCH", f"/api/v4/tasks/{int(task_id)}", body)
            return {"task_id": data.get("id", int(task_id)), "is_completed": True}

        return await self._logged(actor, "complete_task", args, run())
