import asyncio
import sqlite3
from types import SimpleNamespace

import pytest
from telethon.errors import FloodWaitError, PhoneNotOccupiedError

from src.handlers.sales_phone_lookup import answer_phone_lookup, parse_bare_phone
from src.services.core.admin_bot.lookup import AdminLookupMixin
from src.services.core.dispatcher.phone_contact_card import make_phone_search
from src.services.core.telegram import temp_contacts
from src.services.core.telegram.phone_lookup import (
    STATUS_ERROR,
    STATUS_FOUND,
    STATUS_NOT_FOUND,
    PhoneLookupService,
    sources,
    store,
)

PHONE = "+998900001234"


class _Pool:
    def __init__(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(
            "CREATE TABLE users (user_id INTEGER, username TEXT, first_name TEXT, last_name TEXT, phone TEXT);"
            "CREATE TABLE tg_amo_chat_links (tg_user_id INTEGER, username TEXT, phone TEXT);"
            "CREATE TABLE message_logs (id INTEGER PRIMARY KEY, message_text TEXT);"
        )

    async def execute(self, query, params=None):
        return [dict(r) for r in self.conn.execute(query, params or []).fetchall()]

    async def commit(self):
        self.conn.commit()

    def log(self, *texts):
        self.conn.executemany("INSERT INTO message_logs (message_text) VALUES (?)", [(t,) for t in texts])


@pytest.fixture(autouse=True)
def _no_staff(monkeypatch):
    monkeypatch.setattr(sources, "_is_staff", lambda handle: handle == "xodim_acc")
    monkeypatch.delenv("SCOUT_SESSION_STRING", raising=False)


def _run(coro):
    return asyncio.run(coro)


async def _nobody(phone):
    return None


async def _limited(phone):
    raise temp_contacts.TelegramLookupLimited("limit")


def test_linked_client_answers_without_telegram():
    pool = _Pool()
    pool.conn.execute("INSERT INTO users VALUES (7, 'mijoz_ali', 'Ali', '', ?)", (PHONE,))

    async def telegram(phone):
        raise AssertionError("Telegram must not be asked")

    result = _run(PhoneLookupService(pool, prod_lookup=telegram).lookup("90 000 12 34"))
    assert result.status == STATUS_FOUND and result.user["username"] == "mijoz_ali"


def test_link_table_is_used_when_users_has_no_username():
    pool = _Pool()
    pool.conn.execute("INSERT INTO users VALUES (7, NULL, 'Ali', '', ?)", (PHONE,))
    pool.conn.execute("INSERT INTO tg_amo_chat_links VALUES (7, 'mijoz_ali', '998900001234')")
    assert _run(sources.find_linked_user(pool, PHONE))["username"] == "mijoz_ali"


def test_same_tail_in_another_country_is_not_the_client():
    pool = _Pool()
    pool.conn.execute("INSERT INTO users VALUES (7, 'mijoz_ali', 'Ali', '', ?)", (PHONE,))
    pool.log(f"{PHONE} @mijoz_ali")
    foreign = "+7" + "4900001234"
    assert _run(sources.find_linked_user(pool, foreign)) is None
    assert _run(sources.find_candidates(pool, foreign)) == []


def test_message_pair_is_only_a_candidate():
    pool = _Pool()
    pool.log("Ali, +998 90 000-12-34, @Mijoz_Ali", "900001234 t.me/mijoz_ali")
    result = _run(PhoneLookupService(pool, prod_lookup=_nobody).lookup(PHONE))
    assert result.status == STATUS_NOT_FOUND and result.user is None
    assert result.candidates == ["mijoz_ali"]


@pytest.mark.parametrize(
    "text",
    [
        "+998900001234 @birinchi_odam @ikkinchi_odam",
        "+998900001234 va +998900005678 @mijoz_ali",
        "+998900001234 @yordam_bot",
        "+998900001234 ali@example.com",
        "+998900001234 https://t.me/kanal_nomi/55",
        "+998900001234 @xodim_acc",
        "1998900001234567 @mijoz_ali",
    ],
)
def test_ambiguous_messages_give_no_candidate(text):
    pool = _Pool()
    pool.log(text)
    assert _run(sources.find_candidates(pool, PHONE)) == []


def test_signature_handle_is_dropped():
    pool = _Pool()
    pool.log(*[f"+99890000123{i} @reklama_imzo" for i in range(4, 8)])
    assert _run(sources.find_candidates(pool, PHONE)) == []


class _Client:
    def __init__(self, chat=(), public=(), error=None):
        self.chat, self.public, self.error, self.requests = chat, public, error, []

    async def iter_messages(self, entity, *, search, limit):
        assert entity is None and search == "900001234"
        for text in self.chat:
            yield SimpleNamespace(message=text)

    async def __call__(self, request):
        self.requests.append(request)
        if self.error:
            raise self.error
        return SimpleNamespace(messages=[SimpleNamespace(message=t) for t in self.public])


def test_public_posts_are_searched_free_of_charge():
    client = _Client(public=["Doʻkon: +998 90 000 12 34 @dokon_uz"])
    assert _run(sources.find_candidates(_Pool(), PHONE, get_client=lambda: client)) == ["dokon_uz"]
    assert client.requests[0].allow_paid_stars is None


def test_staff_handle_in_storage_does_not_stop_telegram_search():
    pool = _Pool()
    pool.log("+998900001234 @xodim_acc")
    client = _Client(chat=["+998900001234 @mijoz_ali"])
    assert _run(sources.find_candidates(pool, PHONE, get_client=lambda: client)) == ["mijoz_ali"]


def test_closed_public_search_keeps_chat_results():
    client = _Client(chat=["+998900001234 @mijoz_ali"], error=FloodWaitError(request=None, capture=30))
    assert _run(sources.find_candidates(_Pool(), PHONE, get_client=lambda: client)) == ["mijoz_ali"]


def test_telegram_limit_is_not_cached_as_not_found():
    pool = _Pool()
    pool.log("+998900001234 @mijoz_ali")
    result = _run(PhoneLookupService(pool, prod_lookup=_limited).lookup(PHONE))
    assert result.status == STATUS_ERROR and result.candidates == ["mijoz_ali"]
    assert _run(store.get_cached(pool, PHONE)) is None


class _Admin(AdminLookupMixin):
    def __init__(self, error):
        async def client(request):
            raise error

        self.user_client = client

    async def _perform_global_lookup_import_fallback(self, clean_phone):
        raise AssertionError("contact import must not be spent")


def test_unoccupied_number_does_not_spend_contact_import():
    assert _run(_Admin(PhoneNotOccupiedError(request=None))._perform_global_lookup(PHONE)) is None


def test_resolve_flood_is_reported():
    with pytest.raises(FloodWaitError):
        _run(_Admin(FloodWaitError(request=None, capture=60))._perform_global_lookup(PHONE))


def test_import_retry_contacts_means_limited():
    class Client:
        async def get_entity(self, phone):
            raise ValueError("not cached")

        async def __call__(self, request):
            return SimpleNamespace(users=[], imported=[], retry_contacts=[1])

    with pytest.raises(temp_contacts.TelegramLookupLimited):
        _run(temp_contacts.import_temp_contact(Client(), PHONE))


class _Bot:
    def __init__(self):
        self.contacts, self.texts = [], []

    async def send_contact(self, chat_id, **kw):
        self.contacts.append(kw)

    async def send_message(self, chat_id, text, **kw):
        self.texts.append(text)


def _ask_group(pool, lookup, text=PHONE):
    bot = _Bot()
    message = SimpleNamespace(
        text=text, caption=None, bot=bot, chat=SimpleNamespace(id=-100), message_id=5, message_thread_id=1
    )
    _run(answer_phone_lookup(message, PhoneLookupService(pool, prod_lookup=lookup)))
    return bot


def test_group_answer_names_confirmed_username():
    pool = _Pool()
    pool.conn.execute("INSERT INTO users VALUES (7, 'mijoz_ali', 'Ali', '', ?)", (PHONE,))
    bot = _ask_group(pool, _nobody, "900001234 username")
    assert bot.contacts[0]["first_name"] == "Ali"
    assert "@mijoz_ali" in bot.texts[0] and "Taxminiy" not in bot.texts[0]


def test_group_answer_marks_candidate_as_probable():
    pool = _Pool()
    pool.log("+998900001234 @mijoz_ali")
    bot = _ask_group(pool, _nobody)
    assert not bot.contacts and "Taxminiy" in bot.texts[0] and "@mijoz_ali" in bot.texts[0]


def test_username_words_are_not_a_client_name():
    assert parse_bare_phone("900001234 username topib bering") == ("900001234", "")


def _ask_private(pool, lookup):
    replies = []

    async def answer(text, **kw):
        replies.append(text)

    async def answer_contact(**kw):
        return None

    message = SimpleNamespace(
        text=PHONE, from_user=SimpleNamespace(id=1), answer=answer, answer_contact=answer_contact
    )
    service = PhoneLookupService(pool, prod_lookup=lookup, daily_limit=0)
    _run(make_phone_search(is_admin=lambda _: True, perform_global_lookup=service.lookup_card)(message))
    return replies


def test_private_answer_covers_every_outcome():
    empty = _Pool()
    assert "topilmadi" in _ask_private(empty, _nobody)[0]
    assert "ruxsat bermadi" in _ask_private(_Pool(), _limited)[0]
    empty.log("+998900001234 @mijoz_ali")
    assert "Taxminiy" in _ask_private(empty, _nobody)[0]
    empty.conn.execute("INSERT INTO users VALUES (7, 'mijoz_ali', 'Ali', '', ?)", (PHONE,))
    assert "@mijoz_ali" in _ask_private(empty, _nobody)[0]


def test_private_answer_keeps_confirmed_profile_beside_candidates():
    pool = _Pool()
    pool.log("+998900001234 @mijoz_ali")

    async def no_username(phone):
        return {"user_id": 7, "username": None, "first_name": "Ali", "last_name": ""}

    replies = _ask_private(pool, no_username)
    assert "Taxminiy" in replies[0] and "Raqam topildi" in replies[1]
