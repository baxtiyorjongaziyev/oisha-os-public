from datetime import datetime
from types import SimpleNamespace

import pytest

from src.services.core.name_checks import coach


class FakeDB:
    def __init__(self):
        self.state = {}

    async def get_state(self, key):
        return self.state.get(key)

    async def set_state(self, key, value):
        self.state[key] = value


TETAMURA = SimpleNamespace(slug="tetamura", name="Tetamura Tetaborova", role="seller", tg_username="@sh")


def _event(text, sender_id=1, msg_id=10):
    return SimpleNamespace(message=SimpleNamespace(message=text), sender_id=sender_id, chat_id=-100, id=msg_id)


def test_detects_unlabeled_request():
    assert coach.looks_like_unlabeled_request("Kappanboy aka, Namuna Suite House nomini tekshirib bering")
    assert coach.looks_like_unlabeled_request("Dempin nomini bazadan tekshirish kerak")
    assert not coach.looks_like_unlabeled_request("#tekshiruv Dempin")
    assert not coach.looks_like_unlabeled_request("Mijoz bilan gaplashdim, ertaga qoʻngʻiroq qiladi")
    assert not coach.looks_like_unlabeled_request("")


def test_texts_show_format():
    assert "#tekshiruv Nom" in coach.reminder_text("Tetamura")
    assert coach.reminder_text("Tetamura").startswith("Tetamura,")
    intro = coach.intro_text(["@a", "@b"])
    assert intro.startswith("@a, @b,") and "09:30" in intro and "#tekshiruv Nom" in intro


@pytest.mark.asyncio
async def test_reminds_seller_once_per_day(monkeypatch):
    monkeypatch.setattr(coach, "_seller_for", lambda sid: TETAMURA if sid == 1 else None)
    sent = []

    async def send(chat_id, reply_to, text):
        sent.append((chat_id, reply_to, text))

    db, now = FakeDB(), datetime(2026, 12, 16, 11, 0)
    ev = _event("Surfa nomini tekshirib bering")
    assert await coach.maybe_remind(ev, db=db, send=send, now=now)
    assert not await coach.maybe_remind(_event("Andronema nomini tekshiring", msg_id=11), db=db, send=send, now=now)
    assert len(sent) == 1 and sent[0][1] == 10 and sent[0][2].startswith("Tetamurabonu,")
    # Sotuvchi boʻlmagan odamga eslatilmaydi
    assert not await coach.maybe_remind(_event("Nomni tekshiring", sender_id=2), db=FakeDB(), send=send, now=now)


@pytest.mark.asyncio
async def test_no_reminder_at_night(monkeypatch):
    monkeypatch.setattr(coach, "_seller_for", lambda sid: TETAMURA)

    async def send(*a):
        raise AssertionError("should not send")

    assert not await coach.maybe_remind(_event("Nomni tekshiring"), db=FakeDB(), send=send,
                                        now=datetime(2026, 12, 16, 23, 30))


@pytest.mark.asyncio
async def test_intro_sent_once(monkeypatch):
    import src.services.core.crm.team_roster as roster

    monkeypatch.setattr(roster, "get_active_staff", lambda **kw: [TETAMURA])
    calls = []

    class Bot:
        async def send_message(self, **kw):
            calls.append(kw)
            return SimpleNamespace(message_id=5)

    db = FakeDB()
    assert not await coach.run_intro(now=datetime(2026, 12, 16, 9, 59), bot=Bot(), db=db)
    assert await coach.run_intro(now=datetime(2026, 12, 16, 10, 0), bot=Bot(), db=db)
    assert not await coach.run_intro(now=datetime(2026, 12, 16, 10, 5), bot=Bot(), db=db)
    assert len(calls) == 1 and "@sh" in calls[0]["text"]


@pytest.mark.asyncio
async def test_failed_reminder_releases_daily_claim(monkeypatch):
    monkeypatch.setattr(coach, "_seller_for", lambda sid: TETAMURA)
    calls = []

    async def flaky(chat_id, reply_to, text):
        calls.append(reply_to)
        if len(calls) == 1:
            raise RuntimeError("telegram down")

    db, now = FakeDB(), datetime(2026, 12, 16, 11, 0)
    assert not await coach.maybe_remind(_event("Surfa nomini tekshiring", msg_id=1), db=db, send=flaky, now=now)
    assert await coach.maybe_remind(_event("Dempin nomini tekshiring", msg_id=2), db=db, send=flaky, now=now)
    assert calls == [1, 2]


@pytest.mark.asyncio
async def test_intro_goes_to_kappanboy_topic_and_retries_stale_claim(monkeypatch):
    import src.services.core.crm.team_roster as roster
    from src.services.core.name_checks.digest import KAPPANBOY_TOPIC_ID

    monkeypatch.setattr(roster, "get_active_staff", lambda **kw: [TETAMURA])
    calls = []

    class Bot:
        async def send_message(self, **kw):
            calls.append(kw)
            return SimpleNamespace(message_id=7)

    db = FakeDB()
    db.state[coach.INTRO_KEY] = {"status": "sending"}  # kechagi xatodan qolgan, vaqtsiz belgi
    assert await coach.run_intro(now=datetime(2026, 12, 16, 11, 5), bot=Bot(), db=db)
    assert calls[0]["message_thread_id"] == KAPPANBOY_TOPIC_ID
    assert not await coach.run_intro(now=datetime(2026, 12, 16, 19, 0), bot=Bot(), db=FakeDB())


async def test_poll_remembers_usernames_seen_in_group(monkeypatch, tmp_path):
    import src.services.core.crm.team_roster as roster
    from src.services.core.crm.live_usernames import read_seen
    from src.services.core.name_checks import mcp_reader

    db_path = str(tmp_path / "crm.db")
    monkeypatch.setattr(roster, "DEFAULT_DB_PATH", db_path)
    reader = mcp_reader.McpTelegramReader.__new__(mcp_reader.McpTelegramReader)

    async def history(chat, limit):
        return [mcp_reader.to_message({"id": 5, "sender_id": 7100000002, "username": "SigmonMenejer",
                                       "text": "salom"})]

    reader.history = history

    async def pick(userbot):
        return reader

    monkeypatch.setattr(mcp_reader, "pick_reader", pick)

    class Bot:
        async def send_message(self, **kw):
            return SimpleNamespace(message_id=1)

    await coach.poll_sales_group(now=datetime(2026, 12, 16, 11, 0), userbot=None, bot=Bot(), db=FakeDB())
    assert read_seen(db_path) == {7100000002: "SigmonMenejer"}
