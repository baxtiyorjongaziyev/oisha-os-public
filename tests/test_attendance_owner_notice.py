"""Owner Telegram DM attendance notice, no messages or external calls."""
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from src.services.core.attendance import owner_notice as notice, presence_chat as pc, presence_plan, presence_talk

NOW = datetime(2026, 12, 22, 10, tzinfo=timezone(timedelta(hours=5)))


class Db:
    def __init__(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row

    async def execute(self, query, args=()):
        return self.conn.execute(query, args).fetchall()

    async def commit(self):
        self.conn.commit()


@pytest.fixture
async def inbox(monkeypatch):
    db = Db()
    monkeypatch.setattr(pc, "staff", lambda: [pc.Person(111, "sigmona", "Sigmon")])
    monkeypatch.setenv("ATTENDANCE_PRESENCE_CHAT", "1")
    await presence_talk.init_table(db)
    yield db
    db.conn.close()


async def capture(db, text, **kw):
    event = dict(owner_id=42, account_id=42, sender_id=111, chat_id=111,
                 private=True, incoming=True, forwarded=False, bot=False,
                 sent_at=NOW, now=NOW, text=text)
    event.update(kw)
    return await notice.capture(db, **event)


@pytest.mark.parametrize("text", ["Bugun ishga kelolmayman", "Assalomu alaykum aka, bugun kela olmayman",
                                  "Бугун ишга келолмайман", "Ishga bugun borolmayman"])
async def test_notice_before_question_stops_waiting(inbox, text):
    assert await capture(inbox, text) == "recorded"
    row = await pc.get(inbox, "2026-12-22", 111)
    assert row["status"] == pc.OFF and row["asks"] == 0
    assert await presence_plan.next_step(inbox, NOW, pc.staff()) is None
    assert await capture(inbox, text) == "recorded"
    assert (await pc.get(inbox, "2026-12-22", 111))["asks"] == 0


@pytest.mark.parametrize("change", [dict(sender_id=222, chat_id=222), dict(chat_id=222), dict(account_id=43),
                                    dict(private=False), dict(incoming=False), dict(forwarded=True), dict(bot=True),
                                    dict(sent_at=NOW-timedelta(days=1)), dict(sent_at=NOW+timedelta(days=1))])
async def test_wrong_identity_or_date_does_not_record(inbox, change):
    assert await capture(inbox, "Bugun ishga kelolmayman", **change) is None
    assert await pc.get(inbox, "2026-12-22", 111) is None


@pytest.mark.parametrize("text", ["Mijoz bugun kelolmayman dedi", "Bugun uchrashuvga kelolmayman",
                                  "Ertaga kela olmayman", "Bugun kelolmaymanmi?",
                                  "Bugun kelolmayman deb yozgan mijoz", "Bugun kechroq kelaman",
                                  "Bugun kelolmayman, onlayn uchrashuv bor"])
async def test_ambiguous_or_remote_is_not_absence(inbox, text):
    assert await capture(inbox, text) is None
    assert await pc.get(inbox, "2026-12-22", 111) is None


async def test_telegram_business_payload(inbox):
    message = {"from": {"id": 111}, "chat": {"id": 111, "type": "private"},
               "text": "Bugun ishga kelolmayman", "date": int(NOW.timestamp())}
    assert await notice.capture_business(inbox, message, owner_id=42, account_id=42, now=NOW) == "recorded"
    assert await notice.capture_business(inbox, {**message, "forward_origin": {"type": "user"}},
                                         owner_id=42, account_id=42, now=NOW) is None


async def test_userbot_payload(inbox):
    from types import SimpleNamespace as NS

    event = NS(is_private=True, out=False, sender_id=111, chat_id=111,
               message=NS(message="Bugun ishga kelolmayman", date=NOW, fwd_from=None))
    assert await notice.capture_userbot(inbox, event, owner_id=42, account_id=42, now=NOW) == "recorded"
    assert await notice.capture_userbot(inbox, event, owner_id=42, account_id=43, now=NOW) is None


async def test_absence_with_reason_or_remote(inbox):
    assert await capture(inbox, "Bugun oilaviy sababga ko‘ra ishga kela olmayman") == "recorded"
    assert (await pc.get(inbox, "2026-12-22", 111))["status"] == pc.OFF
    assert await capture(inbox, "Bugun ofisga kelolmayman, lekin uydan ishlayman") == "recorded"
    assert (await pc.get(inbox, "2026-12-22", 111))["status"] == pc.REMOTE
