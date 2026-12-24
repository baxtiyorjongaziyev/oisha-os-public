"""HTTP inbox for Amina / Mr.Jon observations (/api/observations).

Same per-bot bearer tokens as /api/tasks (``TASK_REGISTRY_TOKENS``); the bot
identity comes from the token, never from the body. Unset env => 503.
"""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from src.api.routes.task_registry_routes import current_bot
from src.services.core.systematizer.observations import ObservationStore

router = APIRouter(prefix="/api/observations", tags=["observations"])


class Observation(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    chat: str = Field(default="?", max_length=200)
    role: Literal["team", "client"] = "client"


class ObservationBatch(BaseModel):
    items: list[Observation] = Field(min_length=1, max_length=200)


@router.post("")
async def add_observations(batch: ObservationBatch, bot: str = Depends(current_bot)) -> dict:
    store = ObservationStore()
    stored = sum(bool(store.add(bot, item.text, item.chat, item.role)) for item in batch.items)
    # `stored` counts only rows actually written (empty text is dropped; long text is
    # truncated and personal data redacted before storage).
    return {"ok": True, "bot": bot, "received": len(batch.items), "stored": stored}
