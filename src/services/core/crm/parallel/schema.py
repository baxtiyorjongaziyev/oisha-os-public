"""Validated amoCRM mirror and edit contracts."""
from __future__ import annotations

import hashlib
import json
from typing import Annotated, Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import custom_fields as custom
from .contact_schema import ContactAdd, ContactUpdate
from .task_schema import TaskUpdate


# Whole currency units, as amoCRM stores them. The cap only stops typing accidents.
MAX_PRICE = 10**12
FieldKey = Annotated[str, Field(pattern=r"^[1-9][0-9]{0,17}$")]


class RemoteLead(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: int = Field(gt=0, strict=True)
    name: str
    updated_at: int = Field(ge=0)
    pipeline_id: int = Field(gt=0)
    status_id: int = Field(gt=0)
    responsible_user_id: int = Field(gt=0)
    price: int | None = Field(default=None, ge=0)
    is_deleted: bool = False


class NewTask(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    text: str = Field(min_length=1, max_length=1000, pattern=r"\S")
    complete_till: int = Field(gt=0)


class LeadPatch(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str | None = Field(default=None, min_length=1, max_length=256)
    status_id: int | None = Field(default=None, gt=0)
    price: int | None = Field(default=None, ge=0, le=MAX_PRICE)
    responsible_user_id: int | None = Field(default=None, gt=0)
    note: str | None = Field(default=None, min_length=1, max_length=5000, pattern=r"\S")
    task: NewTask | None = None
    task_update: TaskUpdate | None = None
    contact_update: ContactUpdate | None = None
    contact_add: ContactAdd | None = None
    # Field ID -> canonical value (see custom_fields). Null clears the field.
    custom_fields: dict[FieldKey, bool | int | str | list[int] | None] | None = Field(
        default=None, min_length=1, max_length=50)

    @model_validator(mode="after")
    def nonempty(self):
        if not self.model_fields_set or any(
            getattr(self, key) is None for key in self.model_fields_set
        ):
            raise ValueError("At least one non-null change is required")
        alone = (self.note, self.task, self.task_update, self.contact_update, self.contact_add)
        if any(alone) and len(self.model_fields_set) != 1:
            raise ValueError("Send one activity per request")
        if self.name is not None and not self.name.strip():
            raise ValueError("Name cannot be blank")
        return self


class EditRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    patch: LeadPatch


def _content(value: Any) -> Any:
    """Drop ``_links``: amoCRM writes the request's own query string into them, so the
    same lead looks different when read alone and when read from a page."""
    if isinstance(value, dict):
        return {key: _content(item) for key, item in value.items() if key != "_links"}
    return [_content(item) for item in value] if isinstance(value, list) else value


def revision(lead: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(_content(lead), sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def baseline(lead: dict[str, Any], patch: dict | None = None) -> dict[str, Any]:
    from ..seller_field import lead_seller_enum
    # Several sellers share one responsible_user_id. Changes can share a timestamp.
    fields = ("name", "status_id", "pipeline_id", "responsible_user_id", "price", "updated_at")
    result = {**{key: lead.get(key) for key in fields}, "seller_enum": lead_seller_enum(lead)}
    if patch and "custom_fields" in patch:
        result["custom_fields"] = custom.snapshot(lead, patch["custom_fields"])
    return result


# Won and lost. amoCRM uses the same two IDs in every funnel.
CLOSED_STATUSES = {142, 143}


def moved(base: dict, live: dict, patch: dict) -> bool:
    """Did amoCRM change something this waiting edit would overwrite or depend on?

    A PATCH sends only the edited fields, so any other change in amoCRM survives
    it. A new funnel, responsible user or seller, and a deal closed or reopened,
    always stop the edit: its author decided on a different deal.
    """
    guards = ("pipeline_id", "responsible_user_id", "seller_enum")
    edited = [key for key in patch if key not in ("note", "task")]
    if any(base.get(key) != live.get(key) for key in (*guards, *edited)):
        return True
    return (base.get("status_id") in CLOSED_STATUSES) != (live.get("status_id") in CLOSED_STATUSES)


def matches(lead: dict, patch: dict) -> bool:
    return all(custom.matches(lead, value) if key == "custom_fields" else lead.get(key) == value
               for key, value in patch.items())
