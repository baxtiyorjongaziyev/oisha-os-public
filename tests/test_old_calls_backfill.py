"""Eski suhbatlar jim tahlil qilinadi: faqat karta izohi. Maʼlumotlar oʻylab topilgan."""
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from scripts.prod import old_calls_backfill as script
from src.services.call_analytics import helpers, scorer
from src.services.core.call_analyzer import CallAnalyzer
from src.services.core.crm.stage_task_closer import note_messages
from src.time_utils import get_local_now, get_local_timezone

DAY = datetime(2026, 11, 14, 15, 20, tzinfo=get_local_timezone())
SINCE, UNTIL = date(2026, 11, 1), date(2026, 12, 25)
LEAD = {"id": 1, "name": "Asosiy", "status_id": 142, "price": 5}


def _call(uniq: str, when: datetime = DAY, seconds: int = 71, **params) -> dict:
    body = {"uniq": uniq, "duration": seconds, "link": "https://cdn.example.com/a.mp3", **params}
    return {"id": 7, "note_type": "call_in", "created_at": int(when.timestamp()), "params": body}


def _analyzer(calls: list, notes: list | None = None) -> CallAnalyzer:
    amocrm = MagicMock(last_error=None)
    amocrm.get_contact_linked_leads = AsyncMock(return_value=[{"id": 1}])
    amocrm.get_lead = AsyncMock(return_value=LEAD)
    amocrm.get_notes = AsyncMock(return_value=calls)
    amocrm.get_lead_notes = AsyncMock(return_value=notes or [])
    analyzer = CallAnalyzer(amocrm=amocrm, db=None)
    analyzer._fetch_audio_bytes = AsyncMock(return_value=(b"x", "audio/mpeg"))
    analyzer._resolve_manager_name = AsyncMock(return_value="")
    analyzer._transcribe_inline = AsyncMock(return_value="[00:01] Mijoz: Ertaga kelaman")
    analyzer.analyze_transcript = AsyncMock(return_value={"summary": "Kelishildi", "rubrik_amal_qiladi": False})
    return analyzer


@pytest.fixture(autouse=True)
def _restore_clock(monkeypatch):
    monkeypatch.setattr(helpers, "get_local_now", helpers.get_local_now)
    monkeypatch.setattr(scorer, "get_local_now", scorer.get_local_now)


def test_pick_skips_done_short_fresh_and_out_of_range_calls():
    now = get_local_now()
    calls = [
        _call("yangi", DAY + timedelta(days=1)), _call("eski"), _call("qisqa", seconds=5),
        _call("oldin", DAY - timedelta(days=60)), _call("bor"), _call("bugun", now - timedelta(hours=2)),
        _call("yozuvsiz", link=""),
    ]
    rows = script.pick(_analyzer([]), calls, {"bor"}, SINCE, date(2030, 1, 1), now)
    assert [row[1] for row in rows] == ["eski", "yangi"]


def test_done_ids_read_both_kinds_of_analysis():
    texts = ["[AI_CALL_ANALYSIS] Profil\nDavomiylik: 71s | ID: 11", f"{script.MARK}, 1 | ID: 12\nmatn", "Boshqa ID: 13"]
    assert script.done_ids([{"params": {"text": text}} for text in texts]) == {"11", "12"}


@pytest.mark.asyncio
async def test_live_run_only_adds_card_notes():
    analyzer = _analyzer([_call("55")])
    for name in ("_notify_telegram_call_analysis", "_create_follow_up_task", "_log_call_analysis", "_queue_salescoach_voice"):
        setattr(analyzer, name, MagicMock(side_effect=AssertionError(name)))

    assert await script.run(analyzer, 30, SINCE, UNTIL, True) == 0

    lead_id, text = analyzer.amocrm.add_lead_note.call_args.args
    assert lead_id == 1 and text.startswith(f"{script.MARK}, 14.11.2026 15:20 (1:11) | ID: 55\n")
    assert "Kelishildi" in text and "Ertaga kelaman" in text and "AI_CALL_ANALYSIS" not in text
    analyzer.amocrm.add_lead_tag.assert_not_called()
    assert scorer.get_local_now() == DAY and helpers.get_local_now() == DAY
    assert note_messages([{"note_type": "common", "created_at": 1, "params": {"text": text}}]) == []

    analyzer.amocrm.get_lead_notes.return_value = [{"params": {"text": text}}]
    analyzer.amocrm.add_lead_note.reset_mock()
    assert await script.run(analyzer, 30, SINCE, UNTIL, True) == 0
    analyzer.amocrm.add_lead_note.assert_not_called()


@pytest.mark.asyncio
async def test_preview_writes_nothing_and_logs_no_conversation(capsys):
    analyzer = _analyzer([_call("55")])
    assert await script.run(analyzer, 30, SINCE, UNTIL, False) == 0
    analyzer._fetch_audio_bytes.assert_not_called()
    analyzer.amocrm.add_lead_note.assert_not_called()
    assert capsys.readouterr().out == "Tahlilsiz suhbat: 1\n14.11.2026 15:20 (1:11): kutmoqda\n"


@pytest.mark.asyncio
async def test_failed_analysis_is_not_written():
    analyzer = _analyzer([_call("55")])
    analyzer.analyze_transcript.return_value = {"_analysis_failed": True, "summary": "x"}
    assert await script.run(analyzer, 30, SINCE, UNTIL, True) == 1
    analyzer.amocrm.add_lead_note.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("lead", [None, {**LEAD, "status_id": 5}])
async def test_unclear_lead_stops_the_run(lead):
    amocrm = SimpleNamespace(
        get_contact_linked_leads=AsyncMock(return_value=[{"id": 1}, {"id": 2}]), get_lead=AsyncMock(return_value=lead))
    with pytest.raises(RuntimeError):
        await script.find_lead(amocrm, 30)
