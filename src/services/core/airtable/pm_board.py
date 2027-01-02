"""Fresh, field-limited project snapshot for the private PM assistant."""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass
from datetime import date, datetime

from pydantic import BaseModel, Field

from src.services.core.airtable.constants import is_inactive_stage
from src.services.core.airtable.missing_fields import PROJECTS_TABLE_ID, TEAM_TABLE_ID
from src.services.core.airtable.sync import AirtableSync
from src.services.core.airtable_config import airtable_records_page
from src.time_utils import get_local_now


class ProjectFields(BaseModel):
    code: str = Field("", alias="Loyiha ID")
    name: str = Field("", alias="Loyiha nomi")
    pm: list[str] = Field(default_factory=list, alias="PM")
    old: str = Field("", alias="Loyiha bosqichi")
    stage: str = Field("", alias="Jarayon bosqichi (V2)")
    due: str = Field("", alias="END sana")
    step: str = Field("", alias="Keyingi qadam")
    pending: str = Field("", alias="Tasdiq kutilayotgan ish")
    importance: str = Field("", alias="Muhim darajasi")


FIELDS = [field.alias for field in ProjectFields.model_fields.values()]


@dataclass(frozen=True)
class Project:
    title: str
    url: str
    manager: str
    assigned: bool
    stage: str
    state: str
    due: date | None
    days: int | None
    step: str
    pending: str
    urgent: bool

    @property
    def feedback(self) -> bool:
        return bool(self.pending or "feedback" in self.stage.casefold() or "fikr" in self.stage.casefold())

    @property
    def priority(self) -> tuple:
        days = self.days
        if days is not None and days <= 0:
            tier = 0
        elif self.urgent or not self.assigned or days == 1:
            tier = 1
        elif self.feedback or days is None:
            tier = 2
        else:
            tier = 3
        return tier, not self.urgent, self.due or date.max, self.url


def fetch(api, table: str, fields: list[str]) -> list[dict]:
    """Accept empty tables, but reject unfinished pages, loops and duplicates."""
    url = api._table_url(table)
    params = {"pageSize": 100, "fields[]": fields}
    seen = set()
    rows = {}
    for _ in range(50):
        response = api._request("GET", url, params=params, timeout=6)
        batch, offset = airtable_records_page(response, resource=table)
        if not batch and not rows and offset is None:
            return []
        if not batch or offset in seen:
            raise ValueError("Empty page or repeated cursor")
        for row in batch:
            rid = row.get("id")
            if not isinstance(rid, str) or not re.fullmatch(r"rec[A-Za-z0-9]{14}", rid):
                raise ValueError("Invalid record ID")
            if rid in rows or not isinstance(row.get("fields"), dict):
                raise ValueError("Duplicate or invalid record")
            rows[rid] = row
        if not offset:
            return list(rows.values())
        seen.add(offset)
        params = {**params, "offset": offset}
        time.sleep(0.22)
    raise ValueError("Incomplete board")


def _state(stage: str, old: str) -> tuple[str, str]:
    if not stage and not old:
        return "review", "Bosqich kiritilmagan"
    if stage and old and is_inactive_stage(stage) != is_inactive_stage(old):
        return "review", f"Bosqichlar zid · {stage} / {old}"
    selected = stage or old
    return ("closed" if is_inactive_stage(selected) else "active"), selected


def projects(rows: list[dict], team: dict[str, str], base: str, today: date) -> list[Project]:
    if not re.fullmatch(r"app[A-Za-z0-9]{14}", base):
        raise ValueError("Invalid base")
    cards = []
    for row in rows:
        f = ProjectFields.model_validate(row["fields"])
        state, stage = _state(f.stage.strip(), f.old.strip())
        due = date.fromisoformat(f.due) if f.due else None
        manager = ", ".join(team.get(key) or "ismi aniqlanmadi" for key in f.pm)
        cards.append(Project(
            title=f"{f.code} {f.name}".strip() or "Nomsiz loyiha",
            url=f"https://airtable.com/{base}/{PROJECTS_TABLE_ID}/{row['id']}",
            manager=manager or "tayinlanmagan", assigned=bool(f.pm), stage=stage, state=state,
            due=due, days=(due - today).days if due else None,
            step=f.step.strip(), pending=f.pending.strip(), urgent="🔴" in f.importance,
        ))
    return sorted(cards, key=lambda card: card.priority)


def _read() -> tuple[datetime, list[Project]]:
    api = AirtableSync()
    rows = fetch(api, PROJECTS_TABLE_ID, FIELDS)
    if not rows:
        return get_local_now(), []
    names = fetch(api, TEAM_TABLE_ID, ["Ism"])
    team = {row["id"]: str(row["fields"].get("Ism") or "").strip() for row in names}
    now = get_local_now()
    return now, projects(rows, team, api.base_id, now.date())


async def load_board() -> tuple[datetime, list[Project]]:
    return await asyncio.wait_for(asyncio.to_thread(_read), timeout=22)
