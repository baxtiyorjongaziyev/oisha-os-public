"""Per-action owner approval for CRM clients on the portable MCP instance."""

from __future__ import annotations

from html import escape
import json
import re
import secrets
from typing import Any

from .oauth import _HEAD_TPL, _NO_STORE, OwnerApprovedOAuth

READS = frozenset({
    "list_pipelines", "search_leads", "count_leads", "analyze_leads", "list_unsorted",
    "get_lead", "find_contact_by_phone", "get_lead_notes", "get_lead_tasks",
    "list_leads_by_seller", "list_users", "list_lead_fields",
})
WRITES = frozenset({
    "create_lead", "update_lead", "create_contact", "update_contact", "add_note",
    "add_task", "complete_task", "set_lead_seller",
})
APPLY = "apply_approved_crm_change"
TTL = 600
MAX_PENDING = 5
KEY = re.compile(r"[A-Za-z0-9_-]{32}")


class CRMApprovals:
    def __init__(self, oauth: OwnerApprovedOAuth) -> None:
        self.oauth = oauth

    def request(self, client: str, name: str, arguments: dict[str, Any]) -> dict[str, str]:
        if name not in WRITES or not client:
            raise PermissionError("Unapproved CRM operation")
        raw = json.dumps(arguments, ensure_ascii=False, allow_nan=False)
        if len(raw.encode()) > 6000:
            raise ValueError("CRM change is too large to approve")
        action, ticket = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
        payload = {"client": client, "name": name, "arguments": arguments, "action": action}
        with self.oauth.db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            count = conn.execute(
                "SELECT COUNT(*) FROM oauth WHERE kind = 'crm-ticket' AND expires > unixepoch()"
            ).fetchone()[0]
            if count >= MAX_PENDING:
                raise ValueError("Too many CRM changes waiting for owner approval")
            self.oauth.put("crm-ticket", ticket, payload, TTL, conn)
        try:
            sent = self.oauth._notify(
                f"amoCRM: {name} amali uchun alohida tasdiq kerak.",
                "Oʻzgarishni koʻrish", f"{self.oauth.base}/oauth/crm-change?a={ticket}",
            )
        except Exception:
            sent = False
        if not sent:
            self.oauth.read("crm-ticket", ticket, consume=True)
            raise RuntimeError("Owner could not be notified; no CRM change was made")
        return {"status": "pending_approval", "operation_id": action}

    def decide(self, ticket: str, allow: bool) -> bool:
        if not KEY.fullmatch(ticket):
            return False
        with self.oauth.db() as conn:
            payload = self.oauth.read("crm-ticket", ticket, conn=conn, consume=True)
            if not payload:
                return False
            if allow:
                self.oauth.put("crm-approved", payload["action"], payload, TTL, conn)
            return True

    def claim(self, client: str, operation: str) -> dict[str, Any] | None:
        if not KEY.fullmatch(operation):
            return None
        with self.oauth.db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            payload = self.oauth.read("crm-approved", operation, conn=conn)
            if not payload or payload["client"] != client or payload["name"] not in WRITES:
                return None
            return self.oauth.read("crm-approved", operation, conn=conn, consume=True)

    def attach(self, server: Any) -> None:
        from starlette.responses import HTMLResponse

        @server.custom_route("/oauth/crm-change", methods=["GET", "POST"])
        async def approve(request):
            head = _HEAD_TPL.format("amoCRM")
            headers = {**_NO_STORE, "Content-Security-Policy":
                       "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'"}
            if request.method == "POST":
                form = await request.form()
                ok = self.decide(str(form.get("a", "")), form.get("decision") == "allow")
                msg = ("Qaror saqlandi. Ilovaga qayting." if ok else "Soʻrov faol emas.")
                return HTMLResponse(head + f"<h2>{msg}</h2>", headers=headers)

            key = request.query_params.get("a", "")
            payload = self.oauth.read("crm-ticket", key) if KEY.fullmatch(key) else None
            if not payload:
                return HTMLResponse(head + "<h2>Soʻrov faol emas.</h2>", status_code=404,
                                    headers=headers)
            details = escape(json.dumps(payload["arguments"], ensure_ascii=False, indent=2))
            return HTMLResponse(
                head + f"<h2>amoCRM amali: {escape(payload['name'])}</h2>"
                f"<p>Mijoz ID: {escape(payload['client'])}</p>"
                f'<pre style="white-space:pre-wrap;overflow-wrap:anywhere">{details}</pre>'
                f'<form method="post"><input type="hidden" name="a" value="{escape(key)}">'
                '<button name="decision" value="allow">Tasdiqlash</button> '
                '<button name="decision" value="deny">Rad etish</button></form>',
                headers=headers,
            )
