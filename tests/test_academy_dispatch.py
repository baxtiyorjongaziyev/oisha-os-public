from datetime import datetime, timedelta
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.schedulers.academy_watch import cycle
from src.services.core.academy_delivery.dispatch import Delivery
from src.services.core.academy_delivery.policy import ZONE, Journal


@pytest.fixture
def simulation(tmp_path):
    row = {"day": 4, "date": "2026-12-30", "tag": "#PS_04", "video_bytes": 230, "pdf_bytes": 30,
               "caption": "04/64 · Pro Sotuvchi · 00:12 #PS_04",
               "pdf_caption": "04/64 · Mashq daftari #PS_04", "quiz": {
                   "question": "PS 04/64 · Sample?", "options": ["A", "B"], "correct_option": 2,
                   "explanation": "Example",
               }}
    origin = datetime(2026, 12, 30, 9, tzinfo=ZONE)
    video = Obj(id=7, date=origin, message=row["caption"],
                media=Obj(document=Obj(mime_type="video/mp4", size=230)))
    pdf = Obj(id=8, date=origin, message=row["pdf_caption"],
              media=Obj(document=Obj(mime_type="application/pdf", size=30)))
    quiz = Obj(id=9, date=origin + timedelta(hours=1), media=Obj(
        poll=Obj(question=Obj(text=row["quiz"]["question"]), quiz=True, public_voters=False)))
    ch = AsyncMock()
    ch.room_id = -99
    drive = MagicMock()
    now = [origin + timedelta(minutes=16)]
    with Journal(tmp_path / "delivery.sqlite") as journal:
        job = Delivery(ch, drive, journal, clock=lambda: now[0])
        yield job, ch, row, video, pdf, quiz, now


async def test_published_material_is_never_resent(simulation):
    job, ch, row, video, pdf, quiz, now = simulation
    now[0] += timedelta(hours=3)
    ch.snapshot.return_value = ([video, quiz, pdf], [])
    assert await job.check(row) == ("ok", "ok", "ok")
    assert await job.check(row) == ("ok", "ok", "ok")
    ch.post.assert_not_awaited()
    ch.release.assert_not_awaited()


@pytest.mark.parametrize("late_google", [False, True])
async def test_handoff_rechecks_pdf_and_repairs_each_gap_once(simulation, late_google):
    job, ch, row, video, pdf, quiz, now = simulation
    row.update(day=8, date="2027-01-03", tag="#PS_08")
    video.message = row["caption"] = row["caption"].replace("04", "08")
    pdf.message = row["pdf_caption"] = row["pdf_caption"].replace("04", "08")
    quiz.media.poll.question.text = row["quiz"]["question"] = "PS 08/64 · Sample?"
    for item in (video, pdf, quiz):
        item.date += timedelta(days=4)
    rows = [None] * 7 + [row]
    cfg = {"archive": False, "mode": "handoff_1025"}
    now[0] = video.date.replace(hour=10, minute=24, second=59)
    missing, partial, complete = ([video], []), ([video, pdf], []), ([video, pdf, quiz], [])
    ch.snapshot.return_value = missing
    await cycle(job, rows, cfg)
    now[0] += timedelta(seconds=1)
    await cycle(job, rows, dict(cfg, mode="overnight"))
    ch.post.assert_not_awaited()
    ch.snapshot.side_effect = [missing, *([] if late_google else [missing]), partial,
                               partial, complete, complete]
    await cycle(job, rows, cfg)
    await cycle(job, rows, cfg)
    assert ch.post.await_count == (1 if late_google else 2)
    assert job.journal.receipt(8, "pdf") == pdf.id
    assert job.journal.receipt(8, "quiz") == quiz.id


async def test_release_original_before_any_fallback(simulation):
    job, ch, row, video, pdf, _, _clock = simulation
    ch.snapshot.side_effect = [([pdf], [video]), ([pdf], [video]), ([pdf, video], [])]
    assert await job.check(row) == ("ok", "ok", "wait")
    ch.release.assert_awaited_once_with(video.id)
    ch.post.assert_not_awaited()


async def test_racing_primary_during_pdf_preparation(simulation):
    job, ch, row, video, pdf, _, _clock = simulation
    ch.snapshot.side_effect = [([video], []), ([video, pdf], [])]
    assert await job.check(row) == ("ok", "ok", "wait")
    ch.post.assert_not_awaited()


async def test_missing_pdf_is_recovered_once_after_readback(simulation):
    job, ch, row, video, pdf, _, _clock = simulation
    ch.snapshot.side_effect = [([video], []), ([video], []), ([video, pdf], []), ([video, pdf], [])]
    assert (await job.check(row))[1] == "ok"
    await job.check(row)
    ch.post.assert_awaited_once()
    assert ch.post.await_args.args[1] == row["pdf_caption"]
    assert job.journal.receipt(4, "pdf") == pdf.id


async def test_quiz_no_authority_before_google_window_ends(simulation):
    job, ch, row, video, pdf, quiz, now = simulation
    now[0] += timedelta(hours=1)
    ch.snapshot.return_value = ([video, pdf], [])
    assert (await job.check(row))[2] == "wait"
    ch.post.assert_not_awaited()
    now[0] += timedelta(hours=14)
    ch.snapshot.side_effect = [([video, pdf], []), ([video, pdf], []), ([video, pdf, quiz], [])]
    assert (await job.check(row))[2] == "ok"
    assert ch.post.await_args.args[0].correct_answers == [1]
    ch.post.assert_awaited_once()


async def test_ambiguous_timeout_rechecks_history_and_stays_quiet(simulation):
    job, ch, row, video, pdf, _, _clock = simulation
    ch.snapshot.return_value = ([video], [])
    ch.post.side_effect = TimeoutError
    assert (await job.check(row))[1] == "error"
    assert (await job.check(row))[1] == "pending"
    ch.snapshot.return_value = ([video, pdf], [])
    assert (await job.check(row))[1] == "ok"
    ch.post.assert_awaited_once()


async def test_failed_pdf_does_not_suppress_quiz(simulation):
    job, ch, row, video, _, quiz, now = simulation
    now[0] += timedelta(hours=15)
    job.drive.pdf.side_effect = ValueError("source unavailable")
    ch.snapshot.side_effect = [([video], []), ([video], []), ([video], []), ([video, quiz], [])]
    assert await job.check(row) == ("ok", "error", "ok")
    ch.post.assert_awaited_once()
    assert ch.post.await_args.args[0].poll.quiz


async def test_do_not_overwrite_rescheduled_or_ambiguous_items(simulation):
    job, ch, row, video, pdf, _, now = simulation
    video.date = now[0] + timedelta(hours=1)
    ch.snapshot.return_value = ([], [video])
    assert (await job.check(row))[0] == "scheduled"
    ch.release.assert_not_awaited()
    ch.snapshot.return_value = ([video, video], [pdf])
    assert (await job.check(row))[0] == "conflict"
    ch.post.assert_not_awaited()
    ch.release.assert_not_awaited()
