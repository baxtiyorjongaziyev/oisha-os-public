import asyncio
import sqlite3
from types import SimpleNamespace

import pytest

from src.handlers.sales_phone_lookup import answer_phone_lookup, parse_bare_phone
from src.services.core.telegram.phone_lookup import (
    STATUS_FOUND,
    STATUS_INVALID,
    STATUS_LIMIT,
    STATUS_NOT_FOUND,
    PhoneLookupService,
    normalize_phone,
    store,
)


class _Pool:
    """Minimal async db_pool backed by in-memory sqlite."""

    def __init__(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row

    async def execute(self, query, params=None):
        return [dict(r) for r in self.conn.execute(query, params or []).fetchall()]

    async def commit(self):
        self.conn.commit()


def _run(coro):
    return asyncio.run(coro)


def test_normalize_phone():
    assert normalize_phone("90 123 45 67") == "+998901234567"
    assert normalize_phone("+998 (90) 123-45-67") == "+998901234567"
    assert normalize_phone("12345") == ""


@pytest.mark.parametrize(
    "text,phone,name",
    [
        ("90 123 45 67", "90 123 45 67", ""),
        ("Ali Valiyev 901234567", "901234567", "Ali Valiyev"),
        ("+998901234567 mijoz Ali", "+998901234567", "Ali"),
    ],
)
def test_parse_bare_phone_accepts(text, phone, name):
    assert parse_bare_phone(text) == (phone, name)


@pytest.mark.parametrize(
    "text",
    [
        "998901234567 kimning lidi",
        "bugun 901234567 ga qongʻiroq qildim va u ertaga kelishini aytdi",
        "#123456 901234567",
        "salom",
    ],
)
def test_parse_bare_phone_rejects(text):
    assert parse_bare_phone(text)[0] == ""


def test_lookup_caches_and_counts_quota():
    pool = _Pool()
    calls = []

    async def fake(phone):
        calls.append(phone)
        return {"user_id": 7, "username": "ali", "first_name": "Ali", "last_name": ""}

    svc = PhoneLookupService(pool, prod_lookup=fake, daily_limit=5)
    first = _run(svc.lookup("901234567"))
    second = _run(svc.lookup("+998 90 123 45 67"))
    assert first.status == STATUS_FOUND and not first.cached
    assert second.status == STATUS_FOUND and second.cached
    assert calls == ["+998901234567"]


def test_lookup_respects_daily_limit():
    pool = _Pool()

    async def fake(phone):
        return None

    svc = PhoneLookupService(pool, prod_lookup=fake, daily_limit=1)
    assert _run(svc.lookup("901111111")).status == STATUS_NOT_FOUND
    assert _run(svc.lookup("902222222")).status == STATUS_LIMIT
    assert _run(svc.lookup("abc")).status == STATUS_INVALID


def test_not_found_cache_expires():
    pool = _Pool()
    _run(store.put_cached(pool, "+998901234567", None, now_ts=1000))
    assert _run(store.get_cached(pool, "+998901234567", now_ts=1000 + 3600)) == {"found": False, "user": None}
    assert _run(store.get_cached(pool, "+998901234567", now_ts=1000 + store.NOT_FOUND_TTL_SEC + 1)) is None


def test_scout_preferred_over_prod(monkeypatch):
    monkeypatch.delenv("SCOUT_SESSION_STRING", raising=False)

    async def prod(phone):
        raise AssertionError("prod must not be used")

    async def scout(phone):
        return None

    svc = PhoneLookupService(_Pool(), prod_lookup=prod, scout_lookup=scout)
    assert svc.uses_scout and svc.daily_limit == 150
    assert _run(svc.lookup("901234567")).status == STATUS_NOT_FOUND


class _Bot:
    def __init__(self):
        self.sent = []

    async def send_contact(self, chat_id, **kw):
        self.sent.append(("contact", chat_id, kw))

    async def send_message(self, chat_id, text, **kw):
        self.sent.append(("text", chat_id, text, kw))


def _message(text, bot):
    return SimpleNamespace(
        text=text, caption=None, bot=bot, chat=SimpleNamespace(id=-100), message_id=5, message_thread_id=122
    )


def test_answer_sends_contact_card_in_topic():
    async def fake(phone):
        return {"user_id": 7, "username": None, "first_name": "Ali", "last_name": "V"}

    bot = _Bot()
    svc = PhoneLookupService(_Pool(), prod_lookup=fake, daily_limit=5)
    _run(answer_phone_lookup(_message("Sardor 901234567", bot), svc))
    kind, chat_id, kw = bot.sent[0]
    assert kind == "contact" and chat_id == -100
    assert kw["phone_number"] == "+998901234567" and kw["first_name"] == "Sardor"
    assert kw["message_thread_id"] == 122


def test_answer_reports_not_found():
    async def fake(phone):
        return None

    bot = _Bot()
    svc = PhoneLookupService(_Pool(), prod_lookup=fake, daily_limit=5)
    _run(answer_phone_lookup(_message("901234567", bot), svc))
    assert bot.sent[0][0] == "text" and "topilmadi" in bot.sent[0][2]
