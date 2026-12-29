"""Exercise real scheduler and delivery with an isolated fake channel."""
from copy import deepcopy
from datetime import datetime, timedelta
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.schedulers.academy_watch import cycle
from src.services.core.academy_delivery.dispatch import Delivery
from src.services.core.academy_delivery.policy import ZONE, Journal

NOW = datetime(2026, 12, 30, 10, 30, tzinfo=ZONE)
MODE = {"mode": "handoff_1025", "archive": False, "auto_repair": True}


@pytest.fixture
def case(tmp_path):
    quiz = {"question": "PS 04/64 · Sample?", "options": ["A", "B"], "correct_option": 2, "explanation": "B"}
    row = {"day": 4, "tag": "#PS_04", "date": "2026-12-30", "caption": "04/64 · Pro Sotuvchi #PS_04",
               "pdf_caption": "04/64 · Mashq daftari #PS_04", "video_bytes": 23, "pdf_bytes": 5, "quiz": quiz}
    video = Obj(id=10, message=row["caption"], date=NOW, media=Obj(
        document=Obj(id=41, size=23, mime_type="video/mp4")))
    pdf = Obj(id=11, message=row["pdf_caption"], date=NOW, media=Obj(
        document=Obj(id=42, size=5, mime_type="application/pdf")))
    poll = Obj(question=quiz["question"], quiz=True, public_voters=False, id=67,
               answers=[Obj(text="A", option=b"a"), Obj(text="B", option=b"b")])
    test = Obj(id=12, date=NOW, message="", media=Obj(poll=poll, results=Obj(total_voters=2)))
    posts = [video, pdf, test]
    queue = []

    async def remove(keep, extra):
        assert keep.id != extra.id and keep in posts and extra in posts
        posts.remove(extra)

    async def post(media, title, key):
        item = deepcopy(pdf if title else test)
        item.id = 60
        posts.append(item)

    ch = Obj(owner_id=15, room_id=-(10**12 + 42), connect=AsyncMock(), post=AsyncMock(side_effect=post),
             release=AsyncMock(), pdf=AsyncMock(), remove_copy=AsyncMock(side_effect=remove),
             snapshot=AsyncMock(side_effect=lambda: deepcopy((posts, queue))))
    bot = Obj(send_message=AsyncMock(return_value=Obj(chat_id=15, message_id=5)))
    clock = MagicMock(return_value=NOW)
    with Journal(tmp_path / "repair.sqlite") as db:
        job = Delivery(ch, MagicMock(), db, clock=clock)

        async def run(seconds=0, config=MODE):
            clock.return_value = NOW + timedelta(seconds=seconds)
            await cycle(job, [None] * 3 + [row], config, bot_runtime=bot)

        yield Obj(job=job, ch=ch, db=db, row=row, posts=posts, queue=queue, send=bot.send_message, run=run)


def duplicate(case, index, mid=21):
    copy = deepcopy(case.posts[index])
    copy.id = mid
    case.posts.append(copy)
    return copy


async def test_reconcile_then_report_once(case):
    duplicate(case, 0)
    case.posts.pop(1)
    await case.run()
    await case.run(100)
    assert [p.id for p in case.posts] == [10, 12, 60]
    case.ch.remove_copy.assert_awaited_once()
    case.ch.post.assert_awaited_once()
    case.send.assert_awaited_once()
    owner, body = case.send.await_args.args
    assert owner == 15 and "Video" in body and "PDF" in body and "Test" not in body
    assert "oʻchirildi" in body and "tiklandi" in body
    assert "/10" in body and "/60" in body and "/21" not in body


async def test_quiz_keeps_most_votes_and_replaces_old_receipt(case):
    case.db.confirm(4, "quiz", 12)
    extra = duplicate(case, 2)
    extra.media.poll.id = 68
    extra.media.results.total_voters = 11
    duplicate(case, 2, 22)
    await case.run()
    await case.run(180)
    assert [i.id for i in case.posts] == [10, 11, 21]
    assert case.db.receipt(4, "quiz") == 21
    assert case.ch.remove_copy.await_count == 2
    case.send.assert_awaited_once()
    assert "Test" in case.send.await_args.args[1] and "/21" in case.send.await_args.args[1]


async def test_stale_receipt_at_audit_with_no_copy_is_replaced(case):
    case.db.confirm(4, "pdf", 11)
    case.posts.pop(1)
    await case.run(-1)
    case.ch.post.assert_not_awaited()
    await case.run()
    await case.run(90)
    case.ch.post.assert_awaited_once()
    assert case.db.receipt(4, "pdf") == 60
    assert "tiklandi" in case.send.await_args.args[1]


async def test_no_republish_when_old_id_was_edited(case):
    case.db.confirm(4, "pdf", 11)
    case.posts[1] = Obj(id=11, message="Index", date=NOW)
    await case.run()
    case.ch.post.assert_not_awaited()
    assert "tiklandi" not in case.send.await_args.args[1]


async def test_retry_after_1025_timeout_has_stable_key(case):
    case.posts.pop(1)
    post = case.ch.post.side_effect
    case.ch.post.side_effect = TimeoutError()
    await case.run(-296)
    case.send.assert_not_awaited()
    case.ch.post.side_effect = post
    await case.run()
    assert case.ch.post.await_count == 2
    assert len({c.args[2] for c in case.ch.post.await_args_list}) == 1
    assert "tiklandi" in case.send.await_args.args[1]


async def test_later_unresolved_problem_reported_once_then_recovery(case):
    await case.run()
    case.send.assert_not_awaited()
    extra = duplicate(case, 0)
    extra.media.document.id += 1
    await case.run(90)
    await case.run(180)
    case.send.assert_awaited_once()
    assert "2 ta" in case.send.await_args.args[1]
    case.ch.remove_copy.assert_not_awaited()
    case.posts.remove(extra)
    await case.run(300)
    assert case.send.await_count == 2 and "/10" in case.send.await_args.args[1]


async def test_delete_denial_does_not_block_pdf(case):
    duplicate(case, 0)
    case.posts.pop(1)
    case.ch.remove_copy.side_effect = PermissionError()
    await case.run()
    case.ch.post.assert_awaited_once()
    body = case.send.await_args.args[1]
    assert "2 ta" in body and "oʻchirildi" not in body and "/60" in body


@pytest.mark.parametrize("reason", [
    "reply_markup", "pinned", "edit_date", "fwd_from", "grouped_id", "reply_to", "different_day",
    "quiz_option", "answer_key", "timed", "unknown_voters", "no_media", "solution_media",
])
async def test_preserve_non_equivalent_items(case, reason):
    extra = duplicate(case, 2)
    if reason == "pinned":
        extra.pinned = True
        case.posts[2].pinned = True
    elif reason == "different_day":
        extra.date -= timedelta(days=1)
    elif reason == "quiz_option":
        extra.media.poll.answers[0].text = "C"
    elif reason == "answer_key":
        extra.media.results.results = [Obj(correct=True, option=b"a")]
    elif reason == "timed":
        extra.media.poll.close_period = 120
    elif reason == "unknown_voters":
        extra.media.results.total_voters = None
    elif reason == "no_media":
        extra.media.poll.answers[0].media = True
    elif reason == "solution_media":
        extra.media.results.solution_media = True
    else:
        setattr(extra, reason, True)
    await case.run()
    case.ch.remove_copy.assert_not_awaited()
    case.ch.post.assert_not_awaited()
    case.send.assert_awaited_once()
    assert "oʻchirildi" not in case.send.await_args.args[1]


async def test_earlier_recovery_reported_at_audit(case):
    case.posts.pop(1)
    await case.run(-300)
    case.send.assert_not_awaited()
    await case.run()
    await case.run(90)
    case.send.assert_awaited_once()
    assert "PDF" in case.send.await_args.args[1] and "/60" in case.send.await_args.args[1]


@pytest.mark.parametrize("same", [False, True])
async def test_reuploaded_pdf_requires_matching_hash(case, same):
    import hashlib
    case.row["pdf_sha256"] = hashlib.sha256(b"%PDF-").hexdigest()
    duplicate(case, 1).media.document.id = 43
    case.ch.pdf_content = AsyncMock(side_effect=[b"%PDF-", b"%PDF-" if same else b"%PDFx"])
    await case.run()
    assert case.ch.remove_copy.await_count == int(same)
    assert ("oʻchirildi" in case.send.await_args.args[1]) == same


@pytest.mark.parametrize("applied", [False, True])
async def test_delete_timeout_never_blindly_repeated(case, applied):
    extra = duplicate(case, 0)

    async def lose_ack(keep, other):
        if applied:
            case.posts.remove(other)
        raise TimeoutError

    case.ch.remove_copy.side_effect = lose_ack
    await case.run()
    assert (extra not in case.posts) == applied
    case.ch.remove_copy.assert_awaited_once()
    assert ("oʻchirildi" in case.send.await_args.args[1]) == applied


async def test_scheduled_or_racing_copy_never_deleted(case):
    copy = duplicate(case, 0)
    case.queue.append(deepcopy(copy))
    await case.run()
    case.ch.remove_copy.assert_not_awaited()
    case.queue.clear()
    case.ch.snapshot.side_effect = [
        (deepcopy(case.posts), []), (case.posts[:3], []), (case.posts[:3], []),
    ]
    await case.run(90)
    case.ch.remove_copy.assert_not_awaited()


async def test_off_or_early_never_deletes(case):
    duplicate(case, 0)
    await case.run(-1)
    await case.run(config={**MODE, "auto_repair": False})
    case.ch.remove_copy.assert_not_awaited()
    case.ch.post.assert_not_awaited()


async def test_lost_private_ack_checked_before_retry(case):
    duplicate(case, 1)
    case.send.side_effect = TimeoutError()
    await case.run()
    saved = case.send.await_args.args[1]
    runtime = case.send
    assert "oʻchirildi" in saved

    async def history(peer, **kwargs):
        yield Obj(sender_id=peer, raw_text=saved, id=25)

    case.ch.client = Obj(iter_messages=history)
    bot = Obj(backend="aiogram", bot=Obj(id=9), send_message=runtime)
    case.job.clock.return_value = NOW + timedelta(seconds=180)
    await cycle(case.job, [None] * 3 + [case.row], MODE, bot_runtime=bot)
    runtime.assert_awaited_once()
    case.ch.remove_copy.assert_awaited_once()
    assert case.db.db.execute("SELECT notified FROM repair_events").fetchone() == (25,)


async def test_deletion_requires_actual_id_absence_not_just_caption_change(case):
    duplicate(case, 0)

    async def change_in_flight(keep, extra):
        case.posts[-1] = Obj(id=extra.id, date=NOW, message="Index")

    case.ch.remove_copy.side_effect = change_in_flight
    await case.run()
    assert "oʻchirildi" not in case.send.await_args.args[1]


async def test_retry_after_reset_reads_state_before_more_deletes(case):
    duplicate(case, 0)
    original = case.ch.snapshot.side_effect
    reads = 0

    def intermittent():
        nonlocal reads
        reads += 1
        if reads >= 3:
            raise TimeoutError
        return original()

    case.ch.snapshot.side_effect = intermittent
    with pytest.raises(TimeoutError):
        await case.run()
    case.ch.snapshot.side_effect = original
    await case.run(90)
    case.ch.remove_copy.assert_awaited_once()
    case.send.assert_awaited_once()
    assert "oʻchirildi" in case.send.await_args.args[1]
