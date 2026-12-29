"""Archive transport simulations. The only persistent state is a temporary SQLite ledger."""
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from telethon import types

from src.services.core.academy_delivery.archive import backup_step, restored
from src.services.core.academy_delivery.policy import START, ZONE, Journal, nonce

NOW = datetime(2026, 12, 29, 20, tzinfo=ZONE)


def lesson(day):
    return {
        "day": day, "date": str(START + timedelta(days=day - 1)), "tag": f"#PS_{day:02d}",
        "caption": f"{day:02d}/64  ·  Pro Sotuvchi  ·  10:00\n\nLesson {day}\n#PS_{day:02d}",
        "video_bytes": 9000 + day, "video_sha256": f"{day:064x}",
    }


def scheduled(day, *, transcoded=False):
    row = lesson(day)
    when = datetime.fromisoformat(row["date"]).replace(hour=9, second=41, tzinfo=ZONE)
    doc = types.Document(
        id=700 + day, access_hash=34, file_reference=b"initial", date=NOW,
        mime_type="video/mp4", size=row["video_bytes"] + 100 * int(transcoded), dc_id=1,
        attributes=[types.DocumentAttributeVideo(600, 1920, 1080, supports_streaming=True)],
    )
    return types.Message(
        day + 3, types.PeerChannel(42), when, row["caption"],
        media=types.MessageMediaDocument(document=doc),
    )


@pytest.fixture
def channel():
    shelf = []

    async def send(msg, marker, random_id):
        saved = scheduled(msg.id - 3)
        saved.media.document.size = msg.media.document.size
        saved.id = 1000 + msg.id
        saved.peer_id = types.PeerUser(15)
        saved.date = NOW
        saved.message = marker
        saved.media.document.file_reference = b"fresh"
        shelf.append(saved)

    return SimpleNamespace(
        room_id=-32, shelf=shelf, save_video=AsyncMock(side_effect=send),
        saved_videos=AsyncMock(side_effect=lambda: list(shelf)),
        saved_video=AsyncMock(side_effect=lambda mid: next(m for m in shelf if m.id == mid)),
    )


@pytest.fixture
def journal(tmp_path):
    with Journal(tmp_path / "test.db") as journal:
        yield journal


async def test_save_only_one_future_day_at_a_time_and_refresh(channel, journal):
    rows = [lesson(i) for i in range(1, 6)]
    pending = [scheduled(2), scheduled(5), scheduled(4, transcoded=True)]
    pending[2].message = " ".join(pending[2].message.split())
    assert await backup_step(channel, journal, rows, pending, NOW) == 1
    channel.save_video.assert_awaited_once()
    first = channel.shelf[0]
    assert "#OishaPSBackup" in first.message and "#PS_04" in first.message
    assert "704" in first.message and "9104" in first.message
    assert journal.archived() == {4: first.id}
    assert channel.save_video.await_args.args[2] == nonce(-32, 4, "backup")
    assert await backup_step(channel, journal, rows, pending, NOW) == 2
    assert await backup_step(channel, journal, rows, pending, NOW) == 2
    assert channel.save_video.await_count == 2
    media = await restored(channel, journal, rows[3])
    assert media.id.id == 704 and media.id.file_reference == b"fresh"
    channel.saved_video.assert_awaited_once_with(first.id)


async def test_skip_already_delivered_and_earlier_days(channel, journal):
    rows = [lesson(2), lesson(3)]
    assert await backup_step(channel, journal, rows, [scheduled(2)], NOW) == 0
    channel.saved_videos.assert_not_awaited()
    channel.save_video.assert_not_awaited()
    with pytest.raises(ValueError):
        await restored(channel, journal, rows[1])


async def test_index_delay_and_restart_do_not_duplicate(channel, tmp_path):
    rows = [lesson(4)]
    pending = [scheduled(4)]
    db = tmp_path / "archive.db"
    normal = channel.saved_videos
    channel.saved_videos = AsyncMock(return_value=[])
    with Journal(db) as a:
        assert await backup_step(channel, a, rows, pending, NOW) == 0
    with Journal(db) as b:
        assert await backup_step(channel, b, rows, pending, NOW + timedelta(minutes=2)) == 0
        channel.saved_videos = normal
        assert await backup_step(channel, b, rows, pending, NOW + timedelta(minutes=3)) == 1
    with Journal(tmp_path / "recovered.db") as new:
        assert await backup_step(channel, new, rows, pending, NOW + timedelta(hours=1)) == 1
    channel.save_video.assert_awaited_once()


@pytest.mark.parametrize("expired,changed", [(False, False), (True, False), (True, True)])
async def test_restart_after_save_without_scheduled_source(channel, tmp_path, expired, changed):
    rows, db = [lesson(4)], tmp_path / "archive.db"
    normal = channel.saved_videos
    channel.saved_videos = AsyncMock(return_value=[])
    with Journal(db) as first:
        assert await backup_step(channel, first, rows, [scheduled(4)], NOW) == 0
    channel.saved_videos = normal
    when = NOW + timedelta(days=2 if expired else 0)
    with Journal(db) as second:
        if changed:
            channel.shelf[0].media.document.id += 1
            with pytest.raises(ValueError):
                await backup_step(channel, second, rows, [], when)
            assert second.archived() == {}
        else:
            assert await backup_step(channel, second, rows, [], when) == 1
            media = await restored(channel, second, rows[0])
            assert media.id.id == 704
    channel.save_video.assert_awaited_once()


@pytest.mark.parametrize("issue", ["duplicate", "protected", "day", "time", "changed", "missing-tag"])
async def test_untrusted_scheduled_sources_never_saved(issue, channel, journal):
    msg = scheduled(4, transcoded=True)
    pending = [msg]
    if issue == "duplicate":
        pending.append(scheduled(4))
    if issue == "protected":
        msg.noforwards = True
    if issue == "day":
        msg.date += timedelta(days=1)
    if issue == "time":
        msg.date += timedelta(hours=1)
    if issue == "changed":
        msg.message += " edited"
    if issue == "missing-tag":
        msg.message = msg.message.replace("#PS_04", "")
    with pytest.raises(ValueError):
        await backup_step(channel, journal, [lesson(4)], pending, NOW)
    channel.save_video.assert_not_awaited()
    assert journal.archived() == {}


@pytest.mark.parametrize("issue", ["id", "caption", "size", "doc", "attr", "timestamp", "protected"])
async def test_reject_modified_backups(issue, channel, journal):
    row = lesson(4)
    assert await backup_step(channel, journal, [row], [scheduled(4)], NOW) == 1
    saved = channel.shelf[0]
    doc = saved.media.document
    if issue == "id":
        channel.saved_video.side_effect = None
        channel.saved_video.return_value = saved
        saved.id += 1
    if issue == "caption":
        saved.message += "!"
    if issue == "size":
        doc.size += 1
    if issue == "doc":
        doc.id += 1
    if issue == "attr":
        doc.attributes[0].duration += 3
    if issue == "timestamp":
        doc.date += timedelta(minutes=1)
    if issue == "protected":
        saved.noforwards = True
    with pytest.raises(ValueError):
        await restored(channel, journal, row)


async def test_no_receipt_for_changed_or_repeated_cloud_record(channel, journal):
    rows, pending = [lesson(4)], [scheduled(4)]
    with Journal(":memory:") as first:
        await backup_step(channel, first, rows, pending, NOW)
    channel.shelf.append(channel.shelf[0])
    with pytest.raises(ValueError):
        await backup_step(channel, journal, rows, pending, NOW)
    channel.shelf.pop()
    channel.shelf[0].media.document.id += 4
    with pytest.raises(ValueError):
        await backup_step(channel, journal, rows, pending, NOW)
    channel.save_video.assert_awaited_once()
    assert journal.archived() == {}
