"""Synthetic TL records only. No network, account files or real channel IDs."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from telethon import functions, types, utils

from src.services.core.academy_delivery import telegram as tg

OWNER = 81
PEER = types.PeerChannel(42)
ROOM = utils.get_peer_id(PEER)
TITLE = "Private course"
NOW = datetime(2026, 12, 26, 19, 0, tzinfo=UTC)
MARKER = "#OishaPSBackup #PS_04"
QUIZ = {"question": "Pick one", "options": ["A", "B"], "correct_option": 2, "explanation": "Because B"}


def video(mid=11, peer=PEER, caption="Lesson"):
    doc = types.Document(
        id=90, access_hash=87, file_reference=b"ref", date=NOW,
        mime_type="video/mp4", size=10, dc_id=4,
        attributes=[types.DocumentAttributeVideo(19, 640, 480)],
    )
    return types.Message(
        mid, peer, NOW, caption, media=types.MessageMediaDocument(document=doc), out=True,
    )


class Stub:
    def __init__(self):
        self.room = types.Channel(
            42, TITLE, types.ChatPhotoEmpty(), NOW, access_hash=32, broadcast=True,
            admin_rights=types.ChatAdminRights(post_messages=True),
        )
        self.online = True
        self.owner = types.User(OWNER, is_self=True)
        self.history = [video()]
        self.queue = SimpleNamespace(messages=[video(12)])
        self.saved = [video(21, types.PeerUser(OWNER), MARKER)]
        self.calls = []
        self.upload_file = AsyncMock(return_value=types.InputFile(72, 1, "doc.pdf", ""))
        self.get_messages = AsyncMock(return_value=self.saved[0])

    def is_connected(self):
        return self.online

    async def get_me(self):
        return self.owner

    async def get_entity(self, peer):
        assert peer == ROOM
        return self.room

    async def __call__(self, request):
        self.calls.append(request)
        if isinstance(request, functions.messages.GetScheduledHistoryRequest):
            return self.queue
        bytes(request)  # TL schema, including the paired quiz solution/solution_entities
        return getattr(self, "ack", None)

    async def iter_messages(self, peer, **kw):
        self.calls.append((peer, kw))
        for message in self.saved if peer == "me" else self.history:
            yield message


@pytest.fixture
def client():
    return Stub()


@pytest.fixture
def channel(client):
    return tg.Channel(client, OWNER, ROOM, TITLE)


@pytest.mark.parametrize("field,value", [
    ("id", 33), ("broadcast", False), ("left", True), ("megagroup", True),
    ("username", "public"), ("usernames", [SimpleNamespace(active=True)]),
    ("title", "Another"), ("admin_rights", types.ChatAdminRights(post_messages=False)),
])
async def test_reject_wrong_room_even_after_success(channel, client, field, value):
    await channel.connect()
    setattr(client.room, field, value)
    with pytest.raises(RuntimeError):
        await channel.connect()
    with pytest.raises(RuntimeError):
        await channel.post(tg.quiz_media(QUIZ, 44), "", 42)
    assert client.calls == []


async def test_owner_and_online_required(channel, client):
    client.online = False
    with pytest.raises(RuntimeError):
        await channel.connect()
    client.online = True
    client.owner.id += 1
    with pytest.raises(RuntimeError):
        await channel.connect()
    client.owner = types.User(OWNER, bot=True)
    with pytest.raises(RuntimeError):
        await channel.connect()


async def test_snapshot_order_and_release_existing_only(channel, client):
    client.room.creator = True
    client.room.admin_rights = None
    await channel.connect()
    old = video(8)
    old.date = NOW.replace(hour=18, minute=59)
    client.history.append(old)
    published, pending = await channel.snapshot()
    assert [m.id for m in published] == [11]
    assert [m.id for m in pending] == [12]
    assert isinstance(client.calls[0], functions.messages.GetScheduledHistoryRequest)
    assert client.calls[0].hash == 0 and utils.get_peer_id(client.calls[0].peer) == ROOM
    with pytest.raises(RuntimeError):
        await channel.release(99)
    await channel.release(12)
    req = client.calls[-1]
    assert isinstance(req, functions.messages.SendScheduledMessagesRequest)
    assert req.id == [12] and utils.get_peer_id(req.peer) == ROOM
    with pytest.raises(RuntimeError):
        await channel.release(12)


@pytest.mark.parametrize("issue", ["empty", "wrong_peer", "partial", "no_result", "missing_date", "repeated"])
async def test_no_inference_from_ambiguous_history(channel, client, issue):
    await channel.connect()
    if issue == "empty":
        client.history = []
    elif issue == "wrong_peer":
        client.queue.messages[0].peer_id = types.PeerChannel(51)
    elif issue == "partial":
        client.queue.count = 2
    elif issue == "no_result":
        client.queue = None
    elif issue == "missing_date":
        client.history[0].date = None
    else:
        client.history *= 2
    with pytest.raises(RuntimeError):
        await channel.snapshot()
    with pytest.raises(RuntimeError):
        await channel.release(12)


async def test_post_quiz_and_pdf_are_scoped_and_stable(channel, client):
    await channel.connect()
    media = tg.quiz_media(QUIZ, 44)
    await channel.post(media, "", 73)
    req = client.calls[-1]
    assert isinstance(req, functions.messages.SendMediaRequest)
    assert req.random_id == 73 and utils.get_peer_id(req.peer) == ROOM
    assert req.media.poll.quiz and not req.media.poll.public_voters
    assert req.media.poll.hash == 0 and req.media.poll.id == 44
    assert [o.text.text for o in req.media.poll.answers] == ["A", "B"]
    assert req.media.solution == "Because B" and req.media.correct_answers == [1]
    raw = b"%PDF-1.7\n%%EOF"
    pdf = await channel.pdf(raw, "PS-08.pdf")
    client.upload_file.assert_awaited_once_with(raw, file_name="PS-08.pdf")
    assert pdf.mime_type == "application/pdf" and pdf.attributes[0].file_name == "PS-08.pdf"
    await channel.post(pdf, "Test document", 74)
    assert client.calls[-1].message == "Test document" and client.calls[-1].random_id == 74


@pytest.mark.parametrize("wrong", [0, 3, True])
def test_quiz_rejects_invalid_answer(wrong):
    with pytest.raises(ValueError):
        tg.quiz_media({**QUIZ, "correct_option": wrong}, 11)


async def test_silent_self_backup_reuses_media_only(channel, client):
    await channel.connect()
    await channel.save_video(video(), MARKER, 82)
    req = client.calls[-1]
    assert isinstance(req.peer, types.InputPeerSelf) and req.silent
    assert req.message == MARKER and req.random_id == 82
    assert req.media.id.id == 90 and req.media.id.file_reference == b"ref"
    assert not client.upload_file.called
    client.saved += [video(22, types.PeerUser(OWNER), "#OishaPSBackupUnrelated")]
    assert [m.id for m in await channel.saved_videos()] == [21]
    assert ("me", {"search": "#OishaPSBackup", "limit": 128}) in client.calls
    assert (await channel.saved_video(21)).id == 21
    client.get_messages.assert_awaited_once_with("me", ids=21)
    client.get_messages.return_value = client.saved[-1]
    with pytest.raises(RuntimeError):
        await channel.saved_video(22)


async def test_private_video_guards(channel, client):
    await channel.connect()
    for msg in [video(peer=types.PeerChannel(51)), video()]:
        if msg.peer_id.channel_id == 42:
            msg.noforwards = True
        with pytest.raises((RuntimeError, ValueError)):
            await channel.save_video(msg, MARKER, 61)
    with pytest.raises(ValueError):
        await channel.save_video(video(), "ordinary caption", 61)
    invalid = video()
    invalid.media.document.attributes = []
    with pytest.raises(ValueError):
        tg.video_media(invalid)
    client.room.noforwards = True
    await channel.connect()
    with pytest.raises(RuntimeError):
        await channel.save_video(video(), MARKER, 61)
    assert not client.calls


async def test_invalid_upload_and_request_ids_do_not_transmit(channel, client):
    await channel.connect()
    with pytest.raises(ValueError):
        await channel.pdf(b"invalid", "PS-01.pdf")
    with pytest.raises(ValueError):
        await channel.pdf(b"%PDF-1.7", "path/PS-01.pdf")
    with pytest.raises(ValueError):
        await channel.post(tg.quiz_media(QUIZ, 44), "", 0)
    with pytest.raises(TypeError):
        await channel.post(object(), "", 32)
    assert not client.upload_file.called and not client.calls


async def test_empty_schedule_is_valid_but_truncated_history_is_not(channel, client, monkeypatch):
    await channel.connect()
    client.queue.messages.clear()
    assert (await channel.snapshot())[1] == []
    monkeypatch.setattr(tg, "_MAX_HISTORY", 1)
    client.history.append(video(6))
    with pytest.raises(RuntimeError):
        await channel.snapshot()


async def test_backup_search_limit_and_foreign_records_fail_closed(channel, client):
    await channel.connect()
    client.saved = [video(31, types.PeerUser(OWNER + 1), MARKER)]
    with pytest.raises(RuntimeError):
        await channel.saved_videos()
    client.saved = [video(i, types.PeerUser(OWNER), MARKER) for i in range(1, 129)]
    with pytest.raises(RuntimeError):
        await channel.saved_videos()


@pytest.mark.parametrize("reply", ["short", "matched", "unrelated"])
async def test_self_acknowledgement_reads_exact_message_despite_index_lag(channel, client, reply):
    await channel.connect()
    expected = client.saved.pop()
    if reply == "short":
        client.ack = types.UpdateShortSentMessage(expected.id, 33, 1, NOW, out=True)
    else:
        updates = [types.UpdateMessageID(expected.id, random_id=82 if reply == "matched" else 12)]
        client.ack = types.Updates(updates, [], [], NOW, 34)
    await channel.save_video(video(), MARKER, 82)
    if reply == "unrelated":
        assert not await channel.saved_videos()
        client.get_messages.assert_not_awaited()
    else:
        assert await channel.saved_videos() == [expected]
        client.get_messages.assert_awaited_once_with("me", ids=expected.id)
        client.saved.append(expected)
        assert await channel.saved_videos() == [expected]
        assert client.get_messages.await_count == 1


async def test_delete_only_one_verified_published_id_on_this_peer(channel, client):
    client.room.admin_rights.delete_messages = True
    client.history.append(video(12))  # ID also exists in the independent queue.
    await channel.connect()
    (keep, extra), pending = await channel.snapshot()
    with pytest.raises(RuntimeError):
        await channel.remove_copy(keep, pending[0])
    with pytest.raises(RuntimeError):
        await channel.remove_copy(keep, keep)
    await channel.remove_copy(keep, extra)
    deleted = [r for r in client.calls if isinstance(r, functions.channels.DeleteMessagesRequest)]
    assert len(deleted) == 1 and deleted[0].id == [12]
    assert deleted[0].channel.channel_id == PEER.channel_id
    with pytest.raises(RuntimeError):
        await channel.remove_copy(keep, extra)


async def test_missing_delete_permission_keeps_all_posts(channel, client):
    client.history.append(video(12))
    await channel.connect()
    (keep, extra), _ = await channel.snapshot()
    with pytest.raises(RuntimeError):
        await channel.remove_copy(keep, extra)
    assert not any(isinstance(r, functions.channels.DeleteMessagesRequest) for r in client.calls)
