"""Boʻlingan va rasmli nom soʻrovlari.

2026-12-24 dagi haqiqiy holat asosida: sotuvchi 4 ta rasm yuborib, rasmga reply qilib
`#tekshiruv` va faoliyatni yozgan. Nomlar sintetik (mijoz nomlari yozilmaydi).
"""
import base64
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from src.services.core.name_checks import group_watch, mcp_reader, photo_names
from src.services.core.name_checks import tekshiruv_group as tg
from src.services.core.name_checks.digest import format_digest
from src.services.core.name_checks.models import request_name
from src.services.core.name_checks.request_text import read_request

KAPPAN, SIGMONA, TETAMURA, OISHA = 7100000004, 7100000002, 7100000001, 999
STAFF = {KAPPAN, SIGMONA, TETAMURA}
T0 = datetime(2026, 12, 24, 5, 0, tzinfo=timezone.utc)
NAMES = {101: ["Alfava"], 102: ["Betora"], 103: ["Gammadex"], 104: ["Deltosh"]}


# Xabar raqami 100 + mid: 1-raqam Telegramda umumiy boʻlimni bildiradi
def m(mid, sender, text="", reply=870, sec=0, photo=False, album=None, voice=False):
    return SimpleNamespace(
        id=100 + mid, sender_id=sender, message=text, date=T0 + timedelta(seconds=sec), photo=photo, voice=voice,
        reply_to=SimpleNamespace(reply_to_msg_id=reply if reply == 870 else 100 + reply), document=None, file=None, grouped_id=album,
    )


def build(msgs):
    return tg.build_requests(msgs, STAFF, KAPPAN, "kappan_kappayo")


def real_case():
    return [
        *(m(i, SIGMONA, photo=True, album=77) for i in (1, 2, 3, 4)),
        m(5, SIGMONA, "#tekshiruv\n\nFaoliyat: travertin Eski band chiqqanligi uchun shu nomlarni berdila \n\n@kappan_kappayo",
          reply=3, sec=120),
    ]


class Client:
    def __init__(self, msgs):
        self.msgs = msgs

    async def iter_messages(self, chat, limit):
        assert chat == tg.TEKSHIRUV_GROUP_ID
        for msg in sorted(self.msgs, key=lambda x: x.id, reverse=True):
            yield msg


class DB:
    def __init__(self, **state):
        self.state = state

    async def get_state(self, key):
        return self.state.get(key)

    async def set_state(self, key, value):
        self.state[key] = value


@pytest.fixture
def team(monkeypatch):
    import src.services.core.name_checks.collector as collector

    monkeypatch.setattr(collector, "_staff_ids", lambda kappan_id: STAFF)
    monkeypatch.setattr(collector, "_sender_label", lambda sid, fb: "Sigmona")


async def read_all(messages):
    return {msg.id: NAMES[msg.id] for msg in messages if msg.id in NAMES}


async def pending(msgs, read=read_all):
    return await tg.group_pending(Client(msgs), KAPPAN, T0 + timedelta(hours=1), {}, read)


def test_whole_album_is_one_request_and_activity_is_not_a_name():
    (req,) = build(real_case())
    assert req["members"] == {101, 102, 103, 104, 105} and req["photos"] == [101, 102, 103, 104]
    assert req["name"] is None and req["names"] == []
    assert req["activity"].startswith("travertin Eski band")


async def test_photo_names_and_activity_reach_the_list(team):
    (item,) = await pending(real_case())
    assert item.name == "Alfava, Betora, Gammadex, Deltosh" and item.link.endswith("/103")
    text = format_digest([item], T0 + timedelta(hours=1))
    assert "Alfava, Betora, Gammadex, Deltosh</a> (travertin Eski band" in text


async def test_unanswered_photo_stays_on_the_list(team):
    msgs = real_case() + [
        m(6, KAPPAN, "Asosiy sinflar: 19-klass", reply=1, sec=4000), m(7, KAPPAN, "Alfava topshirish mumkin", reply=1),
        m(8, KAPPAN, "Betora band", reply=2), m(9, KAPPAN, "Boʻsh", reply=3),
    ]
    assert [i.name for i in await pending(msgs)] == ["Deltosh"]
    # qolgan rasmdagi nom javob matnida aytilgan boʻlsa yoki rasm oʻqilmasa, soʻrov yopiq
    assert await pending(msgs + [m(10, KAPPAN, "Deltosh ham boʻsh", reply=3)]) == []

    async def nothing(messages):
        return {}

    assert await pending(msgs, nothing) == []
    # matnga berilgan javob hammasiga javob
    assert await pending(real_case() + [m(6, KAPPAN, "Hammasi boʻsh", reply=5)]) == []


async def test_unread_photo_is_called_a_photo(team):
    async def nothing(messages):
        return {}

    assert [i.name for i in await pending(real_case(), nothing)] == [tg.UNNAMED_PHOTO]


def test_two_requests_and_other_sellers_are_not_joined():
    msgs = [
        m(1, SIGMONA, "#tekshiruv Betora"),
        m(2, TETAMURA, photo=True, sec=20),
        m(3, SIGMONA, photo=True, sec=30),
        m(4, SIGMONA, "#tekshiruv\nFaoliyat: mebel", sec=40),
        m(5, TETAMURA, "Deltosh", sec=45),
        m(6, SIGMONA, "#tekshiruv Gammadex", reply=1, sec=60),
    ]
    reqs = {r["anchor"]: r for r in build(msgs)}
    assert reqs[101]["members"] == {101} and reqs[104]["members"] == {103, 104} and reqs[106]["members"] == {106}
    assert reqs[104]["photos"] == [103] and reqs[106]["name"] == "Gammadex"


def test_text_sent_just_before_gives_the_name():
    msgs = [
        m(1, SIGMONA, "Eski suhbat", sec=0), m(2, SIGMONA, "hop", sec=200), m(3, SIGMONA, "Betora", sec=210),
        m(4, SIGMONA, "#tekshiruv\nFaoliyat: mebel\n@kappan_kappayo", sec=240),
    ]
    (req,) = build(msgs)
    assert req["name"] == "Betora" and req["members"] == {103, 104}


def test_photo_sent_together_with_text_belongs_to_it():
    msgs = [m(1, SIGMONA, "Kafe \n@kappan_kappayo"), m(2, SIGMONA, photo=True, sec=1), m(3, KAPPAN, "Band", reply=2, sec=60)]
    reqs = build(msgs)
    assert reqs[0]["members"] == {101, 102} and tg.answered_anchors(msgs, reqs, KAPPAN) == {101}


def test_late_ping_reuses_the_earlier_message():
    msgs = [m(1, TETAMURA, "Betora"), m(2, TETAMURA, "@kappan_kappayo", reply=1, sec=3000)]
    assert [(r["anchor"], r["name"]) for r in build(msgs)] == [(101, "Betora")]


@pytest.mark.parametrize("text,names,activity", [
    ("#tekshiruv \n\nBrend nom: Betora \n\nFaoliyat: nashriyot\n\n@kappan_kappayo", ["Betora"], "nashriyot"),
    ("#tekshiruv\n\nBrend nom: \nBetora \nGammadex \n\nFaoliyat: fastfud", ["Betora", "Gammadex"], "fastfud"),
    ("#tekshiruv\n\nbrend - \"betora\"\n\nxizmatlar:\n1) Studio", ["betora"], "1) Studio"),
    ("#tekshiruv\n\nBetora\n\nFaoliyat: bogʻcha", ["Betora"], "bogʻcha"),
    ("#tekshiruv \nФаолият: уй қуриш \nуй сотиш", [], "уй қуриш"),
    ("#tekshiruv:Betora", ["Betora"], None),
])
def test_request_text_forms(text, names, activity):
    parsed = read_request(text)
    assert (parsed.names, parsed.activity) == (names, activity)


def test_activity_line_is_not_taken_as_name_in_sales_group():
    assert request_name("#tekshiruv\n\nFaoliyat: kiyim") is None
    assert request_name("#tekshiruv\nNom: Betora") == "Betora"


# --- guruhni kuzatish ---

@pytest.fixture
def watch(monkeypatch, tmp_path, team):
    import src.services.core.crm.team_roster as roster

    monkeypatch.setattr(roster, "DEFAULT_DB_PATH", str(tmp_path / "crm.db"))
    seller = SimpleNamespace(slug="sigmona", name="Sigmona Sigmayeva", role="seller")
    monkeypatch.setattr(group_watch.coach, "_seller_for", lambda sid: seller if sid == SIGMONA else None)
    monkeypatch.setattr(group_watch.coach, "remember_names", lambda pairs: 0)
    sent, read = [], []

    async def poll(msgs, db, minutes):
        async def pick(userbot):
            return Client(msgs)

        def reader(client, state, budget):
            async def run(messages):
                read.extend(msg.id for msg in messages)
                return {}
            return run

        class Bot:
            async def send_message(self, **kw):
                sent.append(kw)

        monkeypatch.setattr(mcp_reader, "pick_reader", pick)
        monkeypatch.setattr(photo_names, "photo_reader", reader)
        now = (T0 + timedelta(minutes=minutes)).astimezone(timezone(timedelta(hours=5)))
        return await group_watch.poll_tekshiruv_group(now=now, userbot=None, bot=Bot(), db=db)

    return poll, sent, read


async def test_understood_split_request_gets_no_message(watch):
    poll, sent, read = watch
    assert await poll(real_case(), DB(**{group_watch.GROUP_POLL_KEY: 1}), 10) == 0
    assert sent == [] and read == [104, 103, 102, 101]
    split = [m(1, SIGMONA, "#tekshiruv:Betora"), m(2, SIGMONA, "Faoliyat: savdo\n@kappan_kappayo", reply=1, sec=20)]
    assert await poll(split, DB(**{group_watch.GROUP_POLL_KEY: 1}), 10) == 0 and sent == []


async def test_missing_name_is_asked_once_and_the_answer_is_used(watch, team):
    poll, sent, _ = watch
    db = DB(**{group_watch.GROUP_POLL_KEY: 1})
    nameless = [m(5, SIGMONA, "#tekshiruv\nFaoliyat: mebel\n@kappan_kappayo")]
    assert await poll(nameless, db, 1) == 0  # sotuvchi hali yozayotgan boʻlishi mumkin
    assert await poll(nameless, db, 6) == 1 and await poll(nameless, db, 11) == 0
    assert len(sent) == 1 and sent[0]["reply_to_message_id"] == 105 and "qayta" not in sent[0]["text"]
    asked = nameless + [m(6, OISHA, sent[0]["text"], reply=5, sec=360)]
    for answer in (m(7, SIGMONA, "Betora", reply=6, sec=900), m(7, SIGMONA, "Betora", sec=900)):
        (item,) = await pending(asked + [answer])
        assert (item.key, item.name, item.activity) == ("treq:105", "Betora", "mebel")


async def test_voice_or_first_run_is_not_asked(watch):
    poll, sent, _ = watch
    msgs = [m(4, SIGMONA, voice=True, sec=-60), m(5, SIGMONA, "#tekshiruv\nFaoliyat: mebel")]
    assert await poll(msgs, DB(**{group_watch.GROUP_POLL_KEY: 1}), 6) == 0
    assert await poll([m(5, SIGMONA, "#tekshiruv\nFaoliyat: mebel")], DB(), 6) == 0 and sent == []


# --- rasmdan oʻqish ---

def test_parse_names():
    assert photo_names.parse_names('```{"names": [" Betora ", "betora", "«Gammadex»", 5, ""]}```') == ["Betora", "Gammadex"]
    assert photo_names.parse_names('{"names": []}') == []
    for bad in ("", "UNREADABLE", "{x}", '{"names": "Betora"}'):
        assert photo_names.parse_names(bad) is None


async def test_photo_is_read_once_and_failed_model_is_skipped(monkeypatch):
    asked = []

    def model(name, answer):
        async def read(encoded, mime):
            asked.append(name)
            return answer
        return read

    async def image(client, msg):
        return b"x", "image/png"

    monkeypatch.setattr(photo_names, "_image", image)
    monkeypatch.setattr(photo_names, "READERS", {
        "a": model("a", ""), "b": model("b", '{"names": ["Betora"]}')})
    db, msgs = DB(), [m(1, SIGMONA, photo=True), m(2, SIGMONA, photo=True)]
    assert await photo_names.photo_reader(object(), db, 60)(msgs) == {101: ["Betora"], 102: ["Betora"]}
    assert asked == ["a", "b", "b"]
    await photo_names.photo_reader(object(), db, 60)(msgs)
    assert len(asked) == 3
    assert await photo_names.photo_reader(object(), DB(), 0)(msgs) == {}


async def test_unreadable_photo_stops_after_three_tries(monkeypatch):
    calls = []

    async def image(client, msg):
        calls.append(msg.id)
        raise RuntimeError("telegram down")

    monkeypatch.setattr(photo_names, "_image", image)
    db = DB()
    for _ in range(5):
        assert await photo_names.photo_reader(object(), db, 60)([m(1, SIGMONA, photo=True)]) == {}
    assert len(calls) == photo_names.MAX_TRIES


async def test_mcp_reader_gives_photo_flags_and_bytes():
    msg = mcp_reader.to_message({"id": 1, "sender_id": 5, "date": "2026-12-24T05:00:00+00:00", "media": "photo",
                                 "grouped_id": 77, "reply_to": 870})
    assert msg.photo and msg.grouped_id == 77 and not msg.voice

    class Upstream:
        async def call_tool(self, name, args):
            assert (name, args) == ("tekshiruv_photo", {"message_id": 1})
            return SimpleNamespace(isError=False, content=[
                SimpleNamespace(data=base64.b64encode(b"img").decode(), mimeType="image/jpeg")])

    assert await mcp_reader.McpTelegramReader(Upstream()).photo(1) == (b"img", "image/jpeg")

    class Broken:
        async def call_tool(self, name, args):
            return SimpleNamespace(isError=True, content=[SimpleNamespace(text="Error")])

    with pytest.raises(mcp_reader.McpReadError):
        await mcp_reader.McpTelegramReader(Broken()).photo(1)


def test_short_answers_are_not_names():
    from src.services.core.name_checks.request_text import is_ack

    assert all(is_ack(t) for t in ("hop", "Xoʻp", "Hop boladi", "ha", "Yoʻq.", "Rahmat!", "Logo"))
    assert not any(is_ack(t) for t in ("Hopper", "Betora", "Logoson"))
