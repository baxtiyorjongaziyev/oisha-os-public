"""Synthetic channel and bot only. Never start a Telegram client."""

from datetime import datetime, timedelta
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.schedulers.academy_watch import cycle
from src.services.core.academy_delivery.policy import ZONE, Journal

NOW = datetime(2026, 12, 30, 10, 30, tzinfo=ZONE)
ROOM = -(10**12 + 42)
OWNER = 24
BOT_ID = 18
MODE = {"archive": False, "mode": "handoff_1025"}


@pytest.fixture
def group(tmp_path):
    day = 4
    row = {
        "day": day, "date": "2026-12-30", "tag": "#PS_04",
        "caption": "04/64 · Pro Sotuvchi · Example #PS_04", "video_bytes": 325,
        "pdf_caption": "04/64 · Mashq daftari #PS_04", "pdf_bytes": 70,
        "quiz": {"question": "PS 04/64 · Example?", "options": ["A", "B"]},
    }

    def file(mid, pdf=False):
        doc = Obj(mime_type="application/pdf" if pdf else "video/mp4", size=70 if pdf else 325)
        return Obj(id=mid, date=NOW, document=doc, message=row["pdf_caption" if pdf else "caption"])

    def quiz(mid):
        poll = Obj(question=row["quiz"]["question"], quiz=True, public_voters=False)
        return Obj(id=mid, date=NOW, media=Obj(poll=poll), message="")

    history = [file(11), file(12, True), quiz(13)]
    pending = []
    channel = Obj(room_id=ROOM, owner_id=OWNER, snapshot=AsyncMock(return_value=(history, pending)),
                  connect=AsyncMock(), client=MagicMock())
    bot = Obj(backend="aiogram", bot=Obj(id=BOT_ID), send_message=AsyncMock(
        return_value=Obj(chat_id=OWNER, message_id=45)))
    db = tmp_path / "audit.db"
    with Journal(db) as journal:
        job = Obj(channel=channel, journal=journal, video_cache={}, clock=MagicMock(return_value=NOW),
                  check=AsyncMock(return_value=("ok", "ok", "ok")))
        yield Obj(job=job, history=history, pending=pending, db=db, bot=bot,
                  rows=[None, None, None, row], file=file, quiz=quiz)


async def run(group, offset=0):
    group.job.clock.return_value = NOW + timedelta(seconds=offset)
    await cycle(group.job, group.rows, MODE, bot_runtime=group.bot)


async def test_healthy_check_is_quiet_even_with_queued_copy_and_restarts(group):
    group.pending.append(group.file(16, True))
    group.history.append(group.quiz(13))  # Same ID is one published message.
    await run(group)
    group.history.clear()
    group.history.append(group.file(24))
    with Journal(group.db) as reopened:
        group.job.journal = reopened
        await run(group, 100)
    group.bot.send_message.assert_not_awaited()


async def test_delivery_check_precedes_repair_and_alerts_owner_once(group):
    group.job.journal.confirm(4, "pdf", 12)
    group.pending.append(group.history.pop(1))
    group.history.extend([group.file(14), group.quiz(15)])
    await run(group, -1)
    group.bot.send_message.assert_not_awaited()

    async def fix(*args, **kwargs):
        group.history[:] = [group.file(11), group.file(12, True), group.quiz(13)]
        return "ok", "ok", "ok"

    group.job.check.side_effect = fix
    await run(group)
    await run(group, 90)
    group.bot.send_message.assert_awaited_once()
    sent = group.bot.send_message.await_args
    assert sent.args[0] == OWNER and sent.kwargs["disable_web_page_preview"]
    body = sent.args[1]
    assert all(term in body for term in ["10:30", "#PS_04", "Video 2", "PDF chiqmadi", "Test 2"])
    for mid in [11, 14, 13, 15]:
        assert f"https://t.me/c/42/{mid}" in body
    assert "/12" not in body


@pytest.mark.parametrize("kind,index", [("Video", 0), ("PDF", 1), ("Test", 2)])
async def test_each_kind_may_be_missing(group, kind, index):
    group.history.pop(index)
    await run(group, 40)
    assert f"{kind} chiqmadi" in group.bot.send_message.await_args.args[1]


async def test_edited_post_cannot_hide_another_duplicate(group):
    other = group.file(16, True)
    other.document.size = 75
    group.history.extend([other, group.file(17, True)])
    await run(group)
    body = group.bot.send_message.await_args.args[1]
    assert "PDF 2" in body and "/17" in body and "/16" not in body


async def test_unknown_snapshot_is_not_a_missing_post(group):
    group.job.channel.snapshot.side_effect = RuntimeError("incomplete")
    with pytest.raises(RuntimeError):
        await run(group)
    group.bot.send_message.assert_not_awaited()
    group.job.channel.snapshot.side_effect = None
    group.history.pop()
    await run(group, 90)
    group.bot.send_message.assert_awaited_once()


async def test_bot_unavailable_keeps_initial_report_for_retry(group):
    quiz = group.history.pop()
    await cycle(group.job, group.rows, MODE, bot_runtime=None)
    group.history.append(quiz)
    with Journal(group.db) as reopened:
        group.job.journal = reopened
        await run(group, 90)
    group.bot.send_message.assert_awaited_once()
    assert "Test chiqmadi" in group.bot.send_message.await_args.args[1]


@pytest.mark.parametrize("delivered", [True, False])
async def test_unknown_bot_ack_is_reconciled_before_retry(group, delivered):
    saved = []
    group.history.pop()
    group.bot.send_message.side_effect = TimeoutError()

    async def recent(peer, **filters):
        assert peer == BOT_ID
        assert filters["search"] == "#PS_04"
        for item in saved:
            yield item

    group.job.channel.client.iter_messages = recent
    await run(group)
    group.job.check.assert_awaited_once()
    text = group.bot.send_message.await_args.args[1]
    saved.append(Obj(id=34, sender_id=BOT_ID if delivered else OWNER, raw_text=text))
    group.bot.send_message.side_effect = None
    group.history.append(group.quiz(19))
    with Journal(group.db) as reopened:
        group.job.journal = reopened
        await run(group, 1)
        group.bot.send_message.assert_awaited_once()
        await run(group, 240)
        await run(group, 500)
    assert group.bot.send_message.await_count == (1 if delivered else 2)
    assert group.bot.send_message.await_args.args[1] == text


async def test_never_send_to_non_owner(group):
    group.job.channel.owner_id = ROOM
    group.history.pop()
    await run(group)
    group.bot.send_message.assert_not_awaited()


async def test_in_flight_snapshot_at_1030_is_refreshed_before_repair(group):
    group.job.clock.side_effect = [NOW - timedelta(seconds=1), NOW + timedelta(seconds=1)]
    group.job.channel.snapshot.side_effect = [
        (group.history, []), (group.history[:2], []),
    ]
    await cycle(group.job, group.rows, MODE, bot_runtime=group.bot)
    assert group.job.channel.snapshot.await_count == 2
    assert "Test chiqmadi" in group.bot.send_message.await_args.args[1]


async def test_alert_for_missing_and_late_quiz_is_not_repeated_when_bot_ack_missing(group):
    group.history.pop()
    group.bot.send_message.return_value = Obj(chat_id=OWNER, message_id=None)
    await run(group)
    group.job.check.assert_awaited_once()
    group.bot.send_message.assert_awaited_once()
    previous = group.bot.send_message.await_args.args[1]
    group.bot.backend = "telethon"
    group.bot.client = Obj(get_me=AsyncMock(return_value=Obj(bot=True, id=BOT_ID)))
    group.job.channel.client.iter_messages.return_value.__aiter__.return_value = [
        Obj(id=67, raw_text=previous, sender_id=BOT_ID),
    ]
    await run(group, 240)
    group.bot.send_message.assert_awaited_once()
    group.job.channel.client.iter_messages.assert_called_once()


async def test_no_new_alert_for_yesterdays_lesson_at_midnight(group):
    group.history.pop()
    await run(group, 14 * 3600)
    group.bot.send_message.assert_not_awaited()


async def test_recovery_crossing_deadline_is_reported_as_late(group):
    late = group.history.pop()
    late.date = NOW + timedelta(seconds=2)

    async def slow_repair(*args, **kwargs):
        if late not in group.history:
            group.history.append(late)
        return "ok", "ok", "ok"

    group.job.check.side_effect = slow_repair
    await run(group, -1)
    group.bot.send_message.assert_not_awaited()
    await run(group, 3)
    await run(group, 95)
    group.bot.send_message.assert_awaited_once()
    body = group.bot.send_message.await_args.args[1]
    assert "Test" in body and "10:30:02" in body and "kechikib" in body
    assert "https://t.me/c/42/13" in body and "Test chiqmadi" not in body


async def test_restart_after_deadline_uses_actual_telegram_time(group):
    group.history[0].date = NOW + timedelta(minutes=8, seconds=12)
    await run(group, 600)
    body = group.bot.send_message.await_args.args[1]
    assert "Video" in body and "10:38:12" in body and "/11" in body
