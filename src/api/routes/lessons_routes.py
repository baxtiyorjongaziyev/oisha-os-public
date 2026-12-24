"""Shared lesson ledger API (/api/lessons) for Oisha, Amina and Mr.Jon.

Same per-bot bearer tokens as /api/tasks (``TASK_REGISTRY_TOKENS``); the bot
identity comes from the token. A bot reads the shared lessons plus its own,
and may write only to "shared" or to its own scope. A lesson is adopted after
two distinct pieces of evidence, from any of the three assistants.
"""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from src.api.routes.task_registry_routes import current_bot
from src.services.core import lessons_ledger as ledger

router = APIRouter(prefix="/api/lessons", tags=["lessons"])


class NewLesson(BaseModel):
    rule: str = Field(min_length=5, max_length=300)
    evidence: str = Field(min_length=3, max_length=300)
    scope: Literal["shared", "self"] = "shared"


@router.get("")
async def list_lessons(bot: str = Depends(current_bot)) -> dict:
    rules = ledger.adopted_rules(scopes=(ledger.SHARED, bot), limit=50)
    return {"bot": bot, "rules": rules}


@router.post("")
async def add_lesson(body: NewLesson, bot: str = Depends(current_bot)) -> dict:
    scope = ledger.SHARED if body.scope == "shared" else bot
    try:
        # Evidence is deduplicated on its own text: the same observation reported by
        # two bots is still one piece of evidence. Contributors go to `sources`.
        item = ledger.record(scope, body.rule, body.evidence.strip(), source=bot)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"id": item["id"], "status": item["status"], "sources": item.get("sources", []),
            "newly_adopted": item["newly_adopted"]}
