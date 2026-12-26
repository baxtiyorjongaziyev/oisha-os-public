"""Telegram media vositalari: haqiqiy ffmpeg/Telethon obyektlari, soxta Telegram ulanishi."""
import base64
import io
import json
import shutil
import subprocess
import zipfile
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from PIL import Image
from telethon.tl import functions, types

from src.services.core.telegram_mcp import attachments as media, policy
from src.services.core.telegram_mcp.attachments import convert, extras, read, send, sources
from src.services.core.telegram_mcp.attachments.base import MediaError

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg yoʻq")
SEND = {"send_file", "send_album", "send_voice", "send_video_note", "send_sticker", "send_gif", "send_location",
        "send_dice", "send_checklist", "vote_poll", "send_story", "edit_message_media", "set_profile_photo",
        "edit_chat_photo", "upload_file"}
READ = {"read_media", "get_media_info", "get_stories", "get_stickers", "get_sticker_sets", "get_gif_search"}


class FakeClient:
    """send_file, soʻrov va yuklashlarni yozib boradi."""

    def __init__(self, messages=None, answer=None):
        self.sent, self.requests, self.messages, self.answer = [], [], messages or {}, answer

    async def upload_file(self, path):
        with open(path, "rb") as handle:
            data = handle.read()
        self.last_upload = data
        return types.InputFile(id=1, parts=1, name=path.rsplit("/", 1)[-1], md5_checksum="")

    async def send_file(self, chat, item, **kwargs):
        self.sent.append((chat, item, kwargs))
        if isinstance(item, list):
            return [SimpleNamespace(id=100 + n) for n in range(len(item))]
        return SimpleNamespace(id=100, media=SimpleNamespace(value=4))

    async def get_messages(self, chat, ids):
        return self.messages.get(ids)

    async def download_media(self, message, file, thumb=None):
        with open(file, "wb") as out:
            out.write(message.content)
        return file

    async def __call__(self, request):
        self.requests.append(request)
        return self.answer(request) if callable(self.answer) else self.answer


@pytest.fixture
def telegram(monkeypatch, tmp_path):
    monkeypatch.setenv("TELEGRAM_MCP_MEDIA_DIR", str(tmp_path / "media"))
    client = FakeClient()

    async def connect():
        return client

    async def find_chat(_client, chat_id):
        return chat_id

    for module in (send, extras, read):
        monkeypatch.setattr(module, "connect", connect)
        monkeypatch.setattr(module, "find_chat", find_chat)
        monkeypatch.setattr(module, "clean", lambda v, limit=4096: str(v)[:limit] if v else "", raising=False)
    monkeypatch.setattr(sources, "find_chat", find_chat)
    client.root = sources.media_root()
    return client


def ffmpeg(*args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *map(str, args)], check=True)


@pytest.fixture
def clip(telegram):
    path = telegram.root / "klip.mp4"
    ffmpeg("-f", "lavfi", "-i", "testsrc=s=320x180:d=2:r=10", "-f", "lavfi", "-i", "sine=d=2", "-shortest",
           "-pix_fmt", "yuv420p", path)
    return path.name


def picture(path, size=(900, 600), mode="RGB", form=None):
    Image.new(mode, size, "red").save(path, form)
    return path.name


def attribute(item, kind):
    return next((a for a in item.attributes if isinstance(a, kind)), None)


# --- yuborish ---
async def test_photo_and_document(telegram):
    name = picture(telegram.root / "rasm.png")
    result = json.loads(await send.send_file("me", name, caption="salom", spoiler=True))
    assert result == {"ok": True, "kind": "photo", "message_id": 100}
    chat, item, options = telegram.sent[0]
    assert chat == "me" and isinstance(item, types.InputMediaUploadedPhoto) and item.spoiler
    assert options["caption"] == "salom" and telegram.last_upload.startswith(b"\xff\xd8")
    assert json.loads(await send.send_file("me", name, kind="document"))["kind"] == "document"
    item = telegram.sent[1][1]
    assert item.force_file and item.mime_type == "image/png" and telegram.last_upload.startswith(b"\x89PNG")


@needs_ffmpeg
async def test_round_video_is_square_and_round(telegram, clip):
    assert json.loads(await send.send_video_note("me", clip))["kind"] == "video_note"
    item = telegram.sent[0][1]
    video = attribute(item, types.DocumentAttributeVideo)
    assert video.round_message and video.w == video.h == convert.ROUND_SIZE and 1.5 < video.duration < 2.5
    assert item.mime_type == "video/mp4" and item.thumb is not None


@needs_ffmpeg
async def test_long_round_video_needs_trim(telegram):
    path = telegram.root / "uzun.mp4"
    ffmpeg("-f", "lavfi", "-i", "color=s=64x64:d=63:r=2", "-pix_fmt", "yuv420p", path)
    with pytest.raises(MediaError, match="60"):
        await send.send_video_note("me", path.name)
    assert telegram.sent == []
    await send.send_video_note("me", path.name, trim=True)
    assert attribute(telegram.sent[0][1], types.DocumentAttributeVideo).duration <= 60.5


@needs_ffmpeg
async def test_voice_video_gif_audio(telegram, clip):
    await send.send_voice("me", clip)
    voice = attribute(telegram.sent[-1][1], types.DocumentAttributeAudio)
    assert voice.voice and voice.duration == 2 and len(voice.waveform) == 63
    assert telegram.last_upload.startswith(b"OggS")
    await send.send_file("me", clip)
    item = telegram.sent[-1][1]
    assert attribute(item, types.DocumentAttributeVideo).supports_streaming and item.nosound_video
    await extras.send_gif("me", file_path=clip)
    item = telegram.sent[-1][1]
    assert attribute(item, types.DocumentAttributeAnimated) and attribute(item, types.DocumentAttributeVideo).nosound
    ffmpeg("-i", telegram.root / clip, "-vn", telegram.root / "qoshiq.mp3")
    assert json.loads(await send.send_file("me", "qoshiq.mp3"))["kind"] == "audio"
    assert not attribute(telegram.sent[-1][1], types.DocumentAttributeAudio).voice
    assert json.loads(await send.send_file("me", clip, kind="audio"))["kind"] == "audio"
    assert telegram.sent[-1][1].mime_type == "audio/mp4"


async def test_picture_becomes_sticker(telegram):
    name = picture(telegram.root / "logo.png", (1000, 500), "RGBA")
    assert json.loads(await extras.send_sticker("me", file_path=name))["kind"] == "sticker"
    item = telegram.sent[0][1]
    size = attribute(item, types.DocumentAttributeImageSize)
    assert item.mime_type == "image/webp" and (size.w, size.h) == (512, 256)
    assert attribute(item, types.DocumentAttributeSticker)


async def test_album_groups(telegram):
    names = [picture(telegram.root / f"{n}.jpg") for n in range(3)]
    result = json.loads(await send.send_album("me", names, caption="albom"))
    assert result["message_ids"] == [100, 101, 102] and len(telegram.sent[0][1]) == 3
    (telegram.root / "a.pdf").write_bytes(b"%PDF-1.4")
    with pytest.raises(MediaError, match="Albom"):
        await send.send_file("me", [names[0], "a.pdf"])


async def test_real_telethon_accepts_every_media():
    """Telethon'ning oʻzi tayyor media obyektini oʻzgartirmasdan qabul qilsin."""
    from telethon.utils import get_input_media, is_image

    ready = [types.InputMediaUploadedPhoto(types.InputFile(1, 1, "a.jpg", "")), types.InputMediaDice("🎲"),
             types.InputMediaTodo(types.TodoList(types.TextWithEntities("a", []), [])),
             types.InputMediaVenue(types.InputGeoPoint(1, 2), "a", "b", "", "", "")]
    for item in ready:
        assert get_input_media(item) is item and not is_image(item)


# --- fayldan boshqa turlar ---
async def test_location_dice_checklist(telegram):
    assert json.loads(await extras.send_location("me", 41.3, 69.2))["kind"] == "location"
    assert json.loads(await extras.send_location("me", 41.3, 69.2, title="Ofis"))["kind"] == "venue"
    assert json.loads(await extras.send_location("me", 41.3, 69.2, live_minutes=15))["kind"] == "live_location"
    assert telegram.sent[-1][1].period == 900
    assert json.loads(await extras.send_dice("me"))["value"] == 4
    await extras.send_checklist("me", "Ishlar", ["bir", " ", "ikki"])
    assert [i.title.text for i in telegram.sent[-1][1].todo.list] == ["bir", "ikki"]
    with pytest.raises(MediaError):
        await extras.send_location("me", 141, 69)


async def test_sticker_and_gif_ids_must_come_from_a_search(telegram):
    with pytest.raises(MediaError, match="get_stickers"):
        await extras.send_sticker("me", sticker_id=5)
    document = types.Document(5, 6, b"r", None, "image/webp", 10, 1, [types.DocumentAttributeSticker(
        "👍", types.InputStickerSetEmpty())])
    telegram.answer = SimpleNamespace(documents=[document])
    found = json.loads(await extras.get_stickers("https://t.me/addstickers/Toplam"))
    token = found[0].pop("sticker_id")
    assert isinstance(token, str) and found == [{"emoji": "👍", "type": "image/webp"}]
    assert telegram.requests[0].stickerset.short_name == "Toplam"
    await extras.send_sticker("me", sticker_id=token)
    item = telegram.sent[0][1].id
    assert (item.id, item.access_hash, item.file_reference) == (5, 6, b"r")


async def test_found_id_survives_a_restart_and_long_numbers():
    big = types.Document(5206465012406685830, -8765432109876543211, bytes(range(200, 240)), None, "video/mp4", 10, 1, [])
    item = extras.recall(json.loads(json.dumps(extras.remember(big))), "get_gif_search")
    assert (item.id, item.access_hash, item.file_reference) == (big.id, big.access_hash, big.file_reference)
    for wrong in (big.id, "a.b.c", "1.2", "1.2.***"):
        with pytest.raises(MediaError, match="get_gif_search"):
            extras.recall(wrong, "get_gif_search")


async def test_vote_and_story(telegram):
    poll = SimpleNamespace(answers=[SimpleNamespace(option=b"0"), SimpleNamespace(option=b"1")])
    telegram.messages[7] = SimpleNamespace(id=7, media=SimpleNamespace(poll=poll))
    await extras.vote_poll("me", 7, [2])
    assert telegram.requests[-1].options == [b"1"]
    with pytest.raises(MediaError):
        await extras.vote_poll("me", 7, [3])
    telegram.answer = SimpleNamespace(updates=[types.UpdateStoryID(id=9, random_id=1)])
    name = picture(telegram.root / "hikoya.jpg")
    assert json.loads(await extras.send_story(name, privacy="nobody"))["story_id"] == 9
    assert isinstance(telegram.requests[-1], functions.stories.SendStoryRequest)
    with pytest.raises(MediaError):
        await extras.send_story(name, privacy="hamma")


async def test_edit_media_keeps_the_old_caption(telegram):
    telegram.messages[3] = SimpleNamespace(id=3, message="eski matn", entities=None, media=object())
    name = picture(telegram.root / "yangi.jpg")
    assert json.loads(await send.edit_message_media("me", 3, name))["edited"]
    assert telegram.requests[-1].message == "eski matn"


async def test_unconfirmed_send_is_an_error(telegram):
    async def nothing(*_a, **_k):
        return None

    telegram.send_file = nothing
    with pytest.raises(MediaError, match="tasdiqlanmadi"):
        await extras.send_dice("me")


# --- manbalar ---
async def test_server_files_outside_the_media_folder_are_refused(telegram, tmp_path):
    secret = tmp_path / ".env"
    secret.write_text("KEY=1")
    (telegram.root / "havola").symlink_to(secret)
    for raw in (str(secret), "../.env", "havola", "/etc/passwd", "yoq.jpg", "file:///etc/passwd", "http://a.uz/a.jpg"):
        with pytest.raises(MediaError):
            await send.send_file("me", raw)
    assert telegram.sent == []


@pytest.mark.parametrize("url", ["https://127.0.0.1/a.jpg", "https://169.254.169.254/latest", "https://10.0.0.1/a",
                                 "https://user:x@example.com/a", "https://example.com:8443/a", "https://[::1]/a"])
async def test_internal_links_are_refused(telegram, url):
    with pytest.raises(MediaError):
        await send.send_file("me", url)


async def test_connected_address_is_checked_too():
    class Stream:
        def __init__(self, address):
            self.address = address

        def get_extra_info(self, name):
            return self.address if name == "server_addr" else None

    sources._check_peer(SimpleNamespace(extensions={"network_stream": Stream(("8.8.8.8", 443))}))
    for address in (("127.0.0.1", 443), None):
        with pytest.raises(MediaError):
            sources._check_peer(SimpleNamespace(extensions={"network_stream": Stream(address)}))


async def test_https_file_is_streamed_with_a_name_and_a_limit(telegram, monkeypatch):
    import httpx

    def answer(request):
        if request.url.path == "/r":
            return httpx.Response(302, headers={"location": "/fayl"})
        if request.url.path == "/sahifa":
            return httpx.Response(200, headers={"content-type": "text/html"}, text="<html>")
        return httpx.Response(200, headers={"content-type": "application/pdf"}, content=b"%PDF" * 10)

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(answer), **kw))
    monkeypatch.setattr(sources, "_public_address", lambda host: None)
    monkeypatch.setattr(sources, "_check_peer", lambda reply: None)
    await send.send_file("me", "https://example.com/r")
    assert attribute(telegram.sent[0][1], types.DocumentAttributeFilename).file_name == "fayl.pdf"
    with pytest.raises(MediaError, match="veb-sahifa"):
        await send.send_file("me", "https://example.com/sahifa")
    monkeypatch.setattr(sources, "MAX_BYTES", 5)
    with pytest.raises(MediaError, match="katta"):
        await send.send_file("me", "https://example.com/fayl")


async def test_data_source_and_temp_cleanup(telegram):
    body = base64.b64encode(b"a,b\n1,2").decode()
    assert json.loads(await send.send_file("me", f"data:text/csv;name=jadval.csv;base64,{body}"))["kind"] == "document"
    assert attribute(telegram.sent[0][1], types.DocumentAttributeFilename).file_name == "jadval.csv"
    assert list(telegram.root.glob("job_*")) == []
    with pytest.raises(MediaError):
        await send.send_file("me", "data:text/csv;base64,###")


def telegram_photo(**extra):
    photo = types.Photo(id=11, access_hash=12, file_reference=b"r", date=None, sizes=[], dc_id=1)
    buffer = io.BytesIO()
    Image.new("RGB", (50, 40), "blue").save(buffer, "JPEG")
    return SimpleNamespace(**{"id": 5, "media": types.MessageMediaPhoto(photo=photo), "photo": photo, "noforwards": False,
                              "file": SimpleNamespace(name=None, ext=".jpg", size=900, mime_type="image/jpeg",
                                                      duration=None, width=50, height=40),
                              "content": buffer.getvalue(), "chat_id": 77, **extra})


async def test_telegram_message_is_resent_without_reupload(telegram):
    telegram.messages[5] = telegram_photo()
    for raw in ("tg:me/5", "https://t.me/jonbranding/5", "https://t.me/c/123456/5"):
        await send.send_file("me", raw)
        assert telegram.sent[-1][1].id.access_hash == 12
    await send.send_file("me", "tg:me/5", kind="document")
    assert isinstance(telegram.sent[-1][1], types.InputMediaUploadedDocument)


async def test_protected_media_is_never_opened(telegram):
    photo = types.Photo(id=1, access_hash=1, file_reference=b"", date=None, sizes=[], dc_id=1)
    telegram.messages[1] = telegram_photo(noforwards=True)
    telegram.messages[2] = telegram_photo(media=types.MessageMediaPhoto(photo=photo, ttl_seconds=10))
    for number in (1, 2):
        for call in (send.send_file("me", f"tg:me/{number}"), read.read_media("me", number),
                     read.download_media("me", number)):
            with pytest.raises(MediaError, match="himoyalangan"):
                await call


def test_schedule_time_is_tashkent():
    from src.services.core.telegram_mcp.attachments.base import when

    moment = when((datetime.now(timezone.utc) + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M"))
    assert moment.utcoffset() == timedelta(hours=5)
    for bad in ("2020-01-01T10:00", "ertaga"):
        with pytest.raises(MediaError):
            when(bad)


# --- oʻqish ---
async def test_read_photo_returns_a_picture(telegram):
    telegram.messages[5] = telegram_photo()
    info, image = await read.read_media("me", 5)
    assert json.loads(info)["kind"] == "photo" and image.data.startswith(b"\xff\xd8")
    assert list(telegram.root.glob("job_*")) == []


async def test_open_sessions_can_read_through_the_old_name(telegram):
    """Ochiq suhbatlar yangi vosita nomini koʻrmaydi, eski nom ham mazmunni bersin."""
    telegram.messages[5] = telegram_photo()
    assert json.loads(await read.get_media_info("me", 5))["kind"] == "photo"
    _info, image = await read.get_media_info("me", 5, content=True)
    assert image.data.startswith(b"\xff\xd8")


def file_message(name, content, kind="document", **flags):
    file = SimpleNamespace(name=name, ext="", size=len(content), mime_type="x/y", duration=None, width=None, height=None)
    fields = {"id": 8, "media": types.MessageMediaDocument(), "noforwards": False, "file": file, "content": content,
              "chat_id": 77, "peer_id": "me", **flags}
    return SimpleNamespace(**fields, **({} if kind == "document" else {kind: True}))


@needs_ffmpeg
async def test_read_round_video_gives_frames_and_speech(telegram, clip):
    telegram.messages[8] = file_message("v.mp4", (telegram.root / clip).read_bytes(), "video_note")
    states = iter([SimpleNamespace(pending=False, text="salom")])
    telegram.answer = lambda _request: next(states)
    info, speech, frames = await read.read_media("me", 8)
    assert json.loads(info)["kind"] == "video_note" and json.loads(speech) == {"speech_text": "salom"}
    assert Image.open(io.BytesIO(frames.data)).size == (1280, 1280)


@needs_ffmpeg
async def test_video_sent_as_a_file_still_shows_frames(telegram, clip):
    message = file_message("reklama.mp4", (telegram.root / clip).read_bytes())
    message.file.mime_type = "video/mp4"
    telegram.messages[8] = message
    info, frames = await read.read_media("me", 8)
    assert json.loads(info)["kind"] == "document"
    assert Image.open(io.BytesIO(frames.data)).format == "JPEG"


async def test_voice_without_premium_says_so(telegram):
    from telethon import errors

    def refuse(request):
        raise errors.PremiumAccountRequiredError(request)

    telegram.answer = refuse
    telegram.messages[8] = file_message("a.ogg", b"x", "voice")
    assert "Premium" in (await read.read_media("me", 8))[1]


async def test_read_documents(telegram):
    pages = [Image.new("RGB", (300, 400), color) for color in ("white", "red")]
    buffer = io.BytesIO()
    pages[0].save(buffer, "PDF", save_all=True, append_images=pages[1:])
    telegram.messages[8] = file_message("taklif.pdf", buffer.getvalue())
    _info, text, *images = await read.read_media("me", 8)
    assert json.loads(text)["pages"] == 2 and len(images) == 2
    office = io.BytesIO()
    with zipfile.ZipFile(office, "w") as archive:
        archive.writestr("word/document.xml", "<w:p><w:t>Narx &lt; 5 mln</w:t></w:p>")
    telegram.messages[8] = file_message("shartnoma.docx", office.getvalue())
    assert "Narx < 5 mln" in (await read.read_media("me", 8))[1]
    telegram.messages[8] = file_message("dastur.exe", b"MZ")
    with pytest.raises(MediaError):
        await read.read_media("me", 8)


async def test_download_never_overwrites(telegram):
    telegram.messages[8] = file_message("a.txt", b"1")
    first = json.loads(await read.download_media("me", 8))["file_path"]
    second = json.loads(await read.download_media("me", 8, "../../a.txt"))["file_path"]
    assert (first, second) == ("downloads/a.txt", "downloads/a_2.txt")


# --- ruxsatlar va haqiqiy server ---
def test_every_send_waits_for_the_owner_and_reads_do_not():
    for name in SEND:
        for arguments in ({"chat_id": "me"}, {"chat_id": 1}):
            assert not policy.classify_call(name, {"readOnlyHint": name == "upload_file"}, arguments,
                                            team=frozenset({1})).automatic, name
        assert name == "upload_file" or policy.never_auto(name), name
    for name in READ:
        assert policy.classify_tool(name, {"readOnlyHint": True}).automatic, name


async def test_tools_replace_the_old_ones_on_a_real_server(monkeypatch, telegram):
    import sys

    from mcp.server.fastmcp import FastMCP
    from mcp.types import ToolAnnotations

    server = FastMCP("test")

    @server.tool()
    async def send_file(file_path: str) -> str:
        return "send_file is disabled until allowed roots are configured."

    runtime = SimpleNamespace(ToolAnnotations=ToolAnnotations, mcp=server)
    monkeypatch.setitem(sys.modules, "telegram_mcp", SimpleNamespace(runtime=runtime))
    monkeypatch.setitem(sys.modules, "telegram_mcp.runtime", runtime)
    names = media.register()
    tools = {t.name: t for t in await server.list_tools()}
    assert set(names) == set(tools) == SEND | READ | {"download_media"}
    assert all(tools[n].annotations.readOnlyHint == (n in READ) for n in names)
    assert "kind" in tools["send_file"].inputSchema["properties"] and "tg:me/123" in tools["send_file"].description
    telegram.messages[5] = telegram_photo()
    blocks = await server.call_tool("read_media", {"chat_id": "me", "message_id": 5})
    assert [b.type for b in blocks] == ["text", "image"]


def test_inline_data_cap_before_decode(tmp_path, monkeypatch):
    monkeypatch.setattr(sources, "MAX_INLINE_BYTES", 4, raising=False)
    with pytest.raises(MediaError, match="katta"):
        sources._from_data("data:text/plain;base64," + base64.b64encode(b"123456789").decode(), tmp_path)
    assert not list(tmp_path.iterdir())


def test_office_aggregate_cap_without_decompressing_all(tmp_path, monkeypatch):
    monkeypatch.setattr(read, "MAX_OFFICE_XML_BYTES", 100, raising=False)
    path = tmp_path / "large.pptx"
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for number in range(1, 4):
            archive.writestr(f"ppt/slides/slide{number}.xml", "x" * 75)
    with pytest.raises(MediaError, match="katta"):
        read._office(path, read._OFFICE[".pptx"])


@needs_ffmpeg
async def test_media_probe_refuses_playlist_formats(tmp_path):
    # Synthetic local audio only; no real server files or network involved.
    audio = tmp_path / "synthetic.wav"
    ffmpeg("-f", "lavfi", "-i", "sine=d=0.2", audio)
    playlist = tmp_path / "synthetic.ffconcat"
    playlist.write_text("ffconcat version 1.0\nfile 'synthetic.wav'\n")
    assert (await convert.probe(audio)).audio
    with pytest.raises(MediaError):
        await convert.probe(playlist)
