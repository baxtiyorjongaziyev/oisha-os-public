"""What a card may ask for on one existing task."""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, model_validator

MAX_TEXT = 3000  # robots already write tasks of 1,500 characters
MAX_ID = 2**53 - 1  # the browser reads IDs as numbers


class TaskUpdate(BaseModel):
    """``result`` completes the task; ``text`` and ``complete_till`` change an open one."""
    model_config = ConfigDict(extra="forbid", strict=True)
    id: int = Field(gt=0, le=MAX_ID)
    seen_at: int = Field(ge=0, le=MAX_ID)  # the task's updated_at on the author's screen
    result: str | None = Field(default=None, min_length=1, max_length=1000, pattern=r"\S")
    text: str | None = Field(default=None, min_length=1, max_length=MAX_TEXT, pattern=r"\S")
    complete_till: int | None = Field(default=None, gt=0, le=253402300799)

    @model_validator(mode="after")
    def one_action(self):
        changes = self.model_fields_set - {"id", "seen_at"}
        if not changes or any(getattr(self, key) is None for key in changes):
            raise ValueError("At least one non-null task change is required")
        if "result" in changes and len(changes) != 1:
            raise ValueError("Complete a task separately from editing it")
        return self
