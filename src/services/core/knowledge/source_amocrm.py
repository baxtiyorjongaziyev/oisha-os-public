"""amoCRM source adapter (read-only): recently updated leads + their notes -> text docs."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

SOURCE = "amocrm"


@dataclass
class SourceDoc:
    source_ref: str
    text: str
    updated_at: int


def _field_lines(lead: dict[str, Any]) -> list[str]:
    lines = []
    for cf in lead.get("custom_fields_values") or []:
        values = ", ".join(str(v.get("value", "")) for v in cf.get("values") or [] if v.get("value"))
        if values:
            lines.append(f"{cf.get('field_name', 'maydon')}: {values}")
    tags = ((lead.get("_embedded") or {}).get("tags")) or []
    if tags:
        lines.append("Teglar: " + ", ".join(str(t.get("name", "")) for t in tags))
    return lines


def lead_to_text(lead: dict[str, Any], notes: list[dict[str, Any]]) -> str:
    parts = [f"Lead #{lead.get('id')}: {lead.get('name', '')}"]
    if lead.get("price"):
        parts.append(f"Byudjet: {lead['price']}")
    parts.extend(_field_lines(lead))
    for note in notes[:15]:
        text = str((note.get("params") or {}).get("text", "")).strip()
        if text:
            parts.append(f"Izoh: {text[:800]}")
    return "\n".join(parts)


async def fetch_docs(client: Any, since_ts: int, limit: int = 50) -> list[SourceDoc]:
    """since_ts dan keyin oʻzgargan leadlar. client — AmoCRM service (get_leads, get_lead_notes)."""
    leads = await client.get_leads(
        limit=limit,
        with_contacts=False,
        **{"filter[updated_at][from]": since_ts or None, "order[updated_at]": "asc"},
    )
    docs: list[SourceDoc] = []
    for lead in leads or []:
        lead_id = lead.get("id")
        if not lead_id:
            continue
        try:
            notes = await client.get_lead_notes(int(lead_id))
        except Exception:  # noqa: BLE001 — bitta lead izohi ingestni toʻxtatmasin
            notes = []
        docs.append(
            SourceDoc(
                source_ref=f"amocrm_lead:{lead_id}",
                text=lead_to_text(lead, notes or []),
                updated_at=int(lead.get("updated_at") or 0),
            )
        )
    return docs
