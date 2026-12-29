"""Synthetic CRM tasks only. No live calls, identities or scheduler runs."""
import sys
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from src.services.core.crm.auditor.audit_actions import _create_follow_up
from src.services.core.crm.auditor.tasks_notes import TasksNotesMixin
from src.services.core.crm.task_notifier import digest


NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
LEAD = {"pipeline_id": 11162698, "status_id": 87609522, "responsible_user_id": 7}
ACTION = "Brifdagi maqsadni aniqlang"
HINT = "Amaliyot · <B> & taklif"
ORIGINAL = f"{digest.SYSTEM_TASK_PREFIX}\n{ACTION}"


@pytest.mark.asyncio
async def test_contact_exclusion_also_hides_the_original_row(monkeypatch):
    from src.services.core.crm import non_client_filter

    monkeypatch.setattr(non_client_filter, "is_private_contact", lambda **kw: kw.get("contact_id") == 99)
    for contacts in ({"contacts": [{"id": 99}]}, {"_embedded": {"contacts": [{"id": 99}]}}):
        assert await digest._is_non_client(None, 77, LEAD | contacts)


@pytest.fixture
def advisor(monkeypatch):
    hint = Mock(return_value=HINT)
    monkeypatch.setitem(sys.modules, "src.services.core.academy_coach", SimpleNamespace(crm_hint=hint))
    monkeypatch.setattr("src.utils.task_scheduler.task_deadline", lambda due_in_hours: 123)
    return hint


def auditor():
    instance = TasksNotesMixin()
    instance.amocrm = SimpleNamespace(create_task=AsyncMock(), add_lead_note=Mock())
    return instance


def test_internal_drill_is_not_a_customer_commitment():
    text = ORIGINAL + "\nAmaliyot · PRIVATE_HINT\nSeller addendum"
    saved = {"text": text, "is_completed": True, "result": {"text": "Confirmed"}}
    history = auditor().serialize_tasks([saved])
    assert ACTION in history and "PRIVATE_HINT" not in history
    assert "Confirmed" in history and "Seller addendum" in history
    assert saved["text"] == text
    assert "PRIVATE_HINT" not in digest.clean_task_text(text)
    from src.services.core.crm.task_notifier.reply_followup import digest_items

    details = digest_items([(dict(saved, id=1, entity_id=2), LEAD)])
    assert details[0]["task_text"] == ORIGINAL + "\nSeller addendum"


def pair(number=1, text=ACTION):
    return ({"entity_id": number, "text": text, "complete_till": NOW.timestamp()}, LEAD.copy())


@pytest.mark.asyncio
async def test_exactly_one_original_task_and_no_duplicate_on_rerun(advisor):
    agent = auditor()
    await _create_follow_up(agent, LEAD, 1, ACTION, [], category="Mijoz", summary="SYNTHETIC")
    expected = f"{ORIGINAL}\n{HINT}"
    agent.amocrm.create_task.assert_awaited_once_with(
        element_id=1, text=expected, complete_till=123, responsible_user_id=7,
    )
    agent.amocrm.add_lead_note.assert_not_called()
    advisor.assert_called_once_with(LEAD, ACTION, summary="SYNTHETIC")
    existing = [{"text": expected}]
    await _create_follow_up(agent, LEAD, 1, ACTION, existing, category="Mijoz")
    assert existing == [{"text": expected}]
    assert agent.amocrm.create_task.await_count == advisor.call_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("category,fields", [
    ("Boshqa", {}), ("Mijoz", {"pipeline_id": 0}), ("Mijoz", {"status_id": 142}),
    ("Mijoz", {"status_id": 143}), ("Mijoz", {"status_id": 999}), ("Mijoz", {"status_id": None}),
    ("Mijoz", {"_embedded": {"tags": [{"name": "Tinch qoʻyilsin"}]}}),
])
async def test_unqualified_task_stays_unchanged(advisor, category, fields):
    agent = auditor()
    await _create_follow_up(agent, {**LEAD, **fields}, 1, ACTION, [], category=category)
    advisor.assert_not_called()
    assert agent.amocrm.create_task.await_args.kwargs["text"] == ORIGINAL


@pytest.mark.asyncio
async def test_advisor_failure_preserves_task_and_digest(advisor):
    advisor.side_effect = RuntimeError()
    agent = auditor()
    await _create_follow_up(agent, LEAD, 1, ACTION, [], category="Mijoz")
    assert agent.amocrm.create_task.await_args.kwargs["text"] == ORIGINAL
    message = digest.format_task_digest([pair()], [], NOW)
    assert ACTION in message and "Amaliyot" not in message


def test_digest_renders_once_escapes_and_keeps_source_pairs(advisor):
    recorded = f"{ORIGINAL}\n{HINT}"
    item = pair(text=recorded)
    message = digest.format_task_digest([], [item], NOW)
    assert message.count("Amaliyot · ") == 1
    assert "&lt;B&gt; &amp; taklif" in message and ACTION in message
    assert item[0]["text"] == recorded


def test_advice_never_displaces_due_or_overdue_tasks(advisor):
    rows = [pair(i, "long " * 50) for i in range(1, 61)]
    advisor.return_value = ""
    baseline = digest.format_task_digest(rows[:30], rows[30:], NOW)
    advisor.return_value = HINT
    actual = digest.format_task_digest(rows[:30], rows[30:], NOW)
    assert actual.replace(" · Amaliyot · &lt;B&gt; &amp; taklif", "") == baseline
    assert len(actual) <= digest.TELEGRAM_LIMIT
    assert "… +" in actual
