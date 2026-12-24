"""Bosqich oldinga oʻtganda eski vazifani suhbat dalili bilan yopish (sintetik maʼlumot)."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from src.services.core.crm import stage_task_closer as closer

SALES = 11162698
NEW, TALK, PROPOSAL = 89067962, 87609522, 88871066
CREATED, MOVED = 1_000_000, 1_010_000
QUOTE = "Tijoriy taklifni Telegramga yubordim"


def _event(old, new, ts=MOVED, lead=1, old_pipe=SALES, new_pipe=SALES):
    return {
        "entity_id": lead, "created_at": ts,
        "value_before": [{"lead_status": {"id": old, "pipeline_id": old_pipe}}],
        "value_after": [{"lead_status": {"id": new, "pipeline_id": new_pipe}}],
    }


def _call_note(ts, transcript, call_id="77"):
    text = (
        "[AI_CALL_ANALYSIS] Oisha AI 360° tahlil natijasi\n\nTaklif muhokama qilindi.\n\n📋 **CRM:** x\n"
        f"Sifat bahosi: 5\nKeyingi qadam: shartnoma yuborish\nTranskripsiya (O'zbek):\n{transcript}"
    )
    profile = f"[AI_CALL_ANALYSIS] Oisha AI: Mijoz profili\nQo'ng'iroq: +998 | Davomiylik: 60s | ID: {call_id}"
    return [{"note_type": "common", "created_at": ts, "params": {"text": t}} for t in (text, profile)]


def _amo(notes, tasks=None):
    task = {"id": 5, "created_at": CREATED, "text": "VAZIFA: taklif yuborish\n💡 Konversiya tavsiyasi: x"}
    return SimpleNamespace(
        get_lead_open_tasks=AsyncMock(return_value=[task] if tasks is None else tasks),
        get_lead_notes=AsyncMock(return_value=notes),
        get_task=AsyncMock(return_value={"id": 5, "is_completed": False}),
        update_task_async=AsyncMock(return_value=True),
    )


def _router(quote=QUOTE, done=True, task_id=5):
    row = {"task_id": task_id, "done": done, "how": "Taklifni Telegram orqali yubordi", "quote": quote}
    return SimpleNamespace(generate_text=AsyncMock(return_value=SimpleNamespace(text=json.dumps({"tasks": [row]}))))


@pytest.fixture(autouse=True)
def _isolated():
    closer._seen.clear()
    with patch.object(closer, "telegram_messages", AsyncMock(return_value=[])), patch(
        "src.services.core.crm.privacy_exclusions.is_private_contact", return_value=False
    ):
        yield


@pytest.mark.parametrize("event,expected", [
    (_event(NEW, TALK), True),
    (_event(TALK, PROPOSAL), True),
    (_event(PROPOSAL, 142), True),
    (_event(PROPOSAL, TALK), False),
    (_event(TALK, 143), False),
    (_event(PROPOSAL, 80215334, new_pipe=10123318), True),
    ({"value_after": []}, False),
])
def test_only_forward_moves_count(event, expected):
    assert closer.is_forward(event) is expected


def test_last_move_decides():
    assert closer.moved_leads([_event(NEW, TALK, 10), _event(TALK, 143, 20)]) == {}
    assert closer.moved_leads([_event(TALK, PROPOSAL, 20), _event(NEW, TALK, 10)]) == {1: 20}


@pytest.mark.asyncio
async def test_closes_task_with_how_it_was_done():
    amo = _amo(_call_note(CREATED + 5000, f"[00:01] Menejer: {QUOTE}, ko'ring."))
    assert await closer.close_lead_tasks(amo, 1, MOVED, _router()) == 1
    kwargs = amo.update_task_async.await_args.kwargs
    assert kwargs["is_completed"] is True
    assert "Taklifni Telegram orqali yubordi" in kwargs["result_text"]


@pytest.mark.asyncio
@pytest.mark.parametrize("router", [
    _router(quote="Bunday gap suhbatda umuman yoʻq"), _router(quote=""), _router(done=False), _router(task_id=999),
    _router(quote="shartnoma yuborish"),
])
async def test_without_real_evidence_task_stays_open(router):
    amo = _amo(_call_note(CREATED + 5000, f"Menejer: {QUOTE}"))
    assert await closer.close_lead_tasks(amo, 1, MOVED, router) == 0
    amo.update_task_async.assert_not_awaited()


@pytest.mark.asyncio
async def test_call_that_created_the_task_is_not_evidence():
    amo, router = _amo(_call_note(CREATED - 1, QUOTE) + _call_note(CREATED + 9000, QUOTE)), _router()
    # Ikkinchisi ayni qoʻngʻiroqning qayta tahlili (ID bir xil).
    assert await closer.close_lead_tasks(amo, 1, MOVED, router) == 0
    router.generate_text.assert_not_awaited()


@pytest.mark.asyncio
async def test_task_created_after_move_is_ignored():
    amo = _amo([], tasks=[{"id": 5, "created_at": MOVED + 1, "text": "yangi"}])
    assert await closer.close_lead_tasks(amo, 1, MOVED, _router()) == 0
    amo.get_lead_notes.assert_not_awaited()


@pytest.mark.asyncio
async def test_task_closed_by_seller_meanwhile_is_not_overwritten():
    amo = _amo(_call_note(CREATED + 5000, QUOTE))
    amo.get_task.return_value = {"id": 5, "is_completed": True}
    assert await closer.close_lead_tasks(amo, 1, MOVED, _router()) == 0
    amo.update_task_async.assert_not_awaited()


@pytest.mark.asyncio
async def test_ai_is_asked_again_only_when_conversation_grows():
    amo, router = _amo(_call_note(CREATED + 5000, "Menejer: salom")), _router()
    for _ in range(2):
        assert await closer.close_lead_tasks(amo, 1, MOVED, router) == 0
    assert router.generate_text.await_count == 1
    amo.get_lead_notes.return_value += _call_note(CREATED + 8000, QUOTE, call_id="78")
    assert await closer.close_lead_tasks(amo, 1, MOVED, router) == 1


@pytest.mark.asyncio
async def test_private_lead_is_never_read():
    amo = _amo([])
    with patch("src.services.core.crm.privacy_exclusions.is_private_contact", return_value=True):
        assert await closer.close_lead_tasks(amo, 1, MOVED, _router()) == 0
    amo.get_lead_open_tasks.assert_not_awaited()


@pytest.mark.asyncio
async def test_run_once_survives_one_bad_lead_and_incomplete_history():
    events = [_event(NEW, TALK, lead=1), _event(NEW, TALK, lead=2)]
    with patch("src.services.command_center.daily_closing._amo_get_paged", AsyncMock(return_value=(events, True))), \
            patch.object(closer, "close_lead_tasks", AsyncMock(side_effect=[RuntimeError("x"), 1])):
        assert await closer.run_once(object(), MOVED) == {"moved": 2, "closed": 1, "errors": 1}
    with patch("src.services.command_center.daily_closing._amo_get_paged", AsyncMock(return_value=(events, False))):
        assert (await closer.run_once(object(), MOVED))["closed"] == 0


@pytest.mark.asyncio
async def test_store_finds_telegram_chat_by_deal():
    import sqlite3

    from src.services.core.crm.tg_amo_bridge.store import MessageStore

    conn = sqlite3.connect(":memory:")

    class Pool:
        async def execute(self, sql, params=()):
            return conn.execute(sql, params).fetchall()

    store = MessageStore(Pool())
    await store.upsert_chat_link(42, linked_lead_id=1)
    assert await store.peers_for_lead(1) == [42]
    assert await store.peers_for_lead(2) == []
