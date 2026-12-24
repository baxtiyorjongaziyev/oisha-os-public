import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from src.services.core.name_checks import coach, mcp_reader
from src.services.core.name_checks.collector import is_result_message


def _result(records):
    return SimpleNamespace(isError=False, content=[SimpleNamespace(text=json.dumps({"results": records}))])


class FakeUpstream:
    def __init__(self, by_tool):
        self.by_tool = by_tool
        self.calls = []

    async def call_tool(self, name, args):
        self.calls.append((name, args))
        return _result(self.by_tool.get(name, []))


HIST = [
    {"id": 5, "sender": "Kappanboy", "sender_id": 809, "date": "2026-12-14T10:00:00+00:00",
     "text": "[empty]", "media": "document: Busro - ekspert tekshiruvi xulosasi.pdf", "reply_to": 3},
    {"id": 4, "sender": "Kappanboy", "sender_id": 809, "date": "2026-12-14T09:00:00+00:00", "media": "voice"},
    {"id": 3, "sender": "Ali (@ali) [id=77]", "date": "2026-12-13T09:00:00+00:00", "text": "Salom"},
]


def test_to_message_maps_documents_and_senders():
    msgs = [mcp_reader.to_message(r) for r in HIST]
    assert msgs[0].file.name.endswith(".pdf") and msgs[0].file.mime_type == "application/pdf"
    assert msgs[0].reply_to.reply_to_msg_id == 3 and msgs[0].message == ""
    assert is_result_message(msgs[0]) and not is_result_message(msgs[1])
    assert msgs[2].sender_id == 77 and msgs[2].date == datetime(2026, 12, 13, 9, tzinfo=timezone.utc)


def test_parse_records_raises_on_errors():
    with pytest.raises(mcp_reader.McpReadError):
        mcp_reader.parse_records(SimpleNamespace(isError=True, content=[]))
    with pytest.raises(mcp_reader.McpReadError):
        mcp_reader.parse_records(SimpleNamespace(content=[SimpleNamespace(text="Error: flood wait")]))
    empty = SimpleNamespace(content=[SimpleNamespace(text="No messages found matching the criteria.")])
    assert mcp_reader.parse_records(empty) == []


@pytest.mark.asyncio
async def test_reader_filters_by_user_and_lists_dialogs():
    up = FakeUpstream({"list_messages": HIST, "list_chats": [{"chat_id": -100, "title": "Busro | Jon"}, {"name": "x"}]})
    reader = mcp_reader.McpTelegramReader(up)
    ids = [m.id async for m in reader.iter_messages(-1, from_user=809, limit=10)]
    assert ids == [5, 4]
    name, args = up.calls[0]
    assert name == "list_messages" and args["from_date"] and args["limit"] == mcp_reader.FROM_USER_SCAN_LIMIT
    dialogs = [d async for d in reader.iter_dialogs()]
    assert [(d.id, d.name) for d in dialogs] == [(-100, "Busro | Jon")]
    with pytest.raises(ValueError):
        await reader._call("send_message", {})


@pytest.mark.asyncio
async def test_pick_reader_prefers_authorized_userbot(monkeypatch):
    class Userbot:
        async def is_user_authorized(self):
            return True

    ub = Userbot()
    assert await mcp_reader.pick_reader(ub) is ub
    assert isinstance(await mcp_reader.pick_reader(None), mcp_reader.McpTelegramReader)


class FakeDB:
    def __init__(self):
        self.state = {}

    async def get_state(self, key):
        return self.state.get(key)

    async def set_state(self, key, value):
        self.state[key] = value


@pytest.mark.asyncio
async def test_poll_remembers_first_then_reminds_new(monkeypatch):
    seller = SimpleNamespace(slug="tetamura", name="Tetamura A", role="seller")
    monkeypatch.setattr(coach, "_seller_for", lambda sid: seller if sid == 11 else None)
    history = [{"id": 100, "sender_id": 11, "date": "2026-12-16T05:00:00+00:00", "text": "Eski nomni tekshiring"}]
    up = FakeUpstream({"get_history": history})

    async def fake_pick(_ub):
        return mcp_reader.McpTelegramReader(up)

    monkeypatch.setattr(mcp_reader, "pick_reader", fake_pick)
    sent = []

    class Bot:
        async def send_message(self, **kw):
            sent.append(kw)

    db, now = FakeDB(), datetime(2026, 12, 16, 11, 0)
    assert await coach.poll_sales_group(now=now, userbot=None, bot=Bot(), db=db) == 0  # birinchi aylanish
    history.append({"id": 101, "sender_id": 11, "date": "2026-12-16T06:00:00+00:00", "text": "Surfa nomini tekshirib bering"})
    history.append({"id": 102, "sender_id": 99, "date": "2026-12-16T06:01:00+00:00", "text": "nomni tekshiring"})
    assert await coach.poll_sales_group(now=now, userbot=None, bot=Bot(), db=db) == 1
    assert sent[0]["reply_to_message_id"] == 101 and sent[0]["text"].startswith("Tetamurabonu,")
    assert await coach.poll_sales_group(now=now, userbot=None, bot=Bot(), db=db) == 0


def test_fold_matches_diacritics():
    from src.services.core.name_checks.models import fold, name_tokens

    assert name_tokens("òzboğ") == ["ozbog"]
    assert "ozbog" in fold("ÖZBOĞ | Jon Branding")


@pytest.mark.asyncio
async def test_dialogs_include_common_chats_with_kappanboy(monkeypatch):
    text = ("Chat ID: -1009000001021, Title: Kokandskiy restorant | Jon Branding, Type: Supergroup\n"
            "Chat ID: -9000001022, Title: ÖZBOĞ | Jon Branding, Type: Group (Basic)")

    class Up:
        async def call_tool(self, name, args):
            if name == "get_common_chats":
                assert args["user_id"] == 7100000004
                return SimpleNamespace(isError=False, content=[SimpleNamespace(text=text)])
            return _result([{"chat_id": -9000001022, "title": "ÖZBOĞ | Jon Branding"}, {"chat_id": -7, "title": "Yangi"}])

    monkeypatch.setattr(mcp_reader, "_kappan_id", lambda: 7100000004)
    dialogs = [d async for d in mcp_reader.McpTelegramReader(Up()).iter_dialogs()]
    assert [(d.id, d.name) for d in dialogs] == [
        (-1009000001021, "Kokandskiy restorant | Jon Branding"), (-9000001022, "ÖZBOĞ | Jon Branding"), (-7, "Yangi"),
    ]


@pytest.mark.asyncio
async def test_common_chats_unrecognized_answer_raises(monkeypatch):
    class Up:
        async def call_tool(self, name, args):
            return SimpleNamespace(isError=False, content=[SimpleNamespace(text="Error: flood wait 30s")])

    with pytest.raises(mcp_reader.McpReadError):
        await mcp_reader.McpTelegramReader(Up())._common_chats(1)
