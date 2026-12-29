"""Keep training separate from actual CRM work, commitments and seller notes."""
from __future__ import annotations

TASK_PREFIX = "🤖 Oisha-OS Keyingi Qadam:"
HINT_PREFIX = "Amaliyot · "


def original_task(task: dict) -> dict:
    text = task.get("text")
    if not isinstance(text, str) or not text.startswith(TASK_PREFIX):
        return task
    before, marker, after = text.partition(f"\n{HINT_PREFIX}")
    if not marker:
        return task
    _, sep, notes = after.partition("\n")
    return {**task, "text": before + sep + notes}
