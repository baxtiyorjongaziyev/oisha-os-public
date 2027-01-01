"""Oisha javob berilgan nomlarni oʻzi aniqlaydi. Sintetik maʼlumotlar: nomlar va ID lar oʻylab topilgan."""
import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from src.handlers import name_check_digest_reply as h
from src.services.core.name_checks import collector, digest as nd, job
from src.services.core.name_checks import tekshiruv_group as tg
from src.services.core.name_checks.models import EXPERT, NameCheck
from tests.test_name_check_digest import GROUP, KAPPAN, FakeBot, FakeClient, FakeDB, FakeMessage
from tests.test_tekshiruv_group import SIGMONA, STAFF, T0, m

NOW = datetime(2026, 12, 16, 9, 30, tzinfo=timezone.utc)


def _requests(msgs):
    reqs = tg.build_requests(msgs, STAFF, KAPPAN, "kappan_kappayo")
    waiting, _ = tg.open_requests(msgs, reqs, KAPPAN)
    return reqs, {r["anchor"] for r in waiting}


def test_mention_under_the_experts_question_is_the_same_request():
    msgs = [
        m(37, SIGMONA, "#tekshiruv Betora\nFaoliyat: texnika"),
        m(39, KAPPAN, "Tovarlar roʻyxati kerak", reply=37, minutes=10),
        m(40, KAPPAN, "1-klass, 2-klass", reply=37, minutes=11),
        m(46, SIGMONA, "@kappan_kappayo", reply=39, minutes=60),
    ]
    reqs, waiting = _requests(msgs)
    assert [(r["anchor"], r["name"]) for r in reqs] == [(37, "Betora")]
    assert waiting == {37}  # sotuvchi qayta soʻradi, javob hali yoʻq
    _, waiting = _requests(msgs + [m(47, KAPPAN, "11-klass asosiy", reply=40, minutes=90)])
    assert waiting == set()


def test_experts_words_never_become_the_name():
    reqs, _ = _requests([
        m(39, KAPPAN, "Tovarlar roʻyxati kerak", reply=12),  # asl soʻrov oʻqilgan oraliqdan eski
        m(46, SIGMONA, "@kappan_kappayo", reply=39, minutes=60),
    ])
    assert [r["name"] for r in reqs] == [None]


def test_new_name_under_the_experts_message_is_a_new_request():
    reqs, waiting = _requests([
        m(37, SIGMONA, "#tekshiruv Betora"),
        m(39, KAPPAN, "Band ekan", reply=37, minutes=10),
        m(46, SIGMONA, "#tekshiruv Gammadex", reply=39, minutes=60),
    ])
    assert {r["anchor"]: r["name"] for r in reqs} == {37: "Betora", 46: "Gammadex"} and waiting == {46}


def test_answer_without_reply_is_matched_by_name():
    ask = m(37, SIGMONA, "#tekshiruv Betora")
    by_text = m(48, KAPPAN, "“Betora” brendi uchun 4 ta klassda topshirish kerak", minutes=60)
    by_file = m(48, KAPPAN, "", minutes=60)
    by_file.document, by_file.file = object(), SimpleNamespace(name="Betora - ekspert tekshiruvi.pdf")
    question = m(48, KAPPAN, "Betora qaysi faoliyat?", minutes=60)
    longer = m(48, KAPPAN, "Betoraplast band ekan", minutes=60)
    earlier = m(30, KAPPAN, "Betora boʻsh", minutes=-60)
    assert _requests([ask, by_text])[1] == set() and _requests([ask, by_file])[1] == set()
    for other in (question, longer, earlier):
        assert _requests([ask, other])[1] == {37}


def test_every_name_must_be_answered_when_there_is_no_reply():
    ask = m(37, SIGMONA, "#tekshiruv\nNomlar:\nBetora\nGammadex")
    first, second = m(48, KAPPAN, "Betora boʻsh", minutes=60), m(49, KAPPAN, "Gammadex band", minutes=61)
    assert _requests([ask, first])[1] == {37}
    assert _requests([ask, first, second])[1] == set()


async def test_follow_up_has_its_own_key(monkeypatch):
    msgs = [
        m(37, SIGMONA, "#tekshiruv Betora"), m(39, KAPPAN, "Band", reply=37, minutes=5),
        m(46, SIGMONA, "@kappan_kappayo", reply=39, minutes=60),
    ]
    monkeypatch.setattr(collector, "_staff_ids", lambda kappan_id: STAFF)
    monkeypatch.setattr(collector, "_sender_label", lambda sid, fb: "Sigmona")
    client, now = FakeClient({tg.TEKSHIRUV_GROUP_ID: msgs}), T0 + timedelta(hours=2)
    # Birinchi javob “bajarildi” deb belgilangan boʻlsa ham, qayta soʻralgani koʻrinadi
    items = await tg.group_pending(client, KAPPAN, now, {"treq:37": {}})
    assert [(i.key, i.name, i.link) for i in items] == [("treq:46", "Betora", tg.link(46))]
    msgs.append(m(47, KAPPAN, "11-klass", reply=46, minutes=70))
    answered = set()
    assert await tg.group_pending(client, KAPPAN, now, {}, None, answered) == [] and answered == {"treq:46"}


@pytest.fixture
def quiet_group(monkeypatch):
    """Xulosa yuborilgan, lekin keyin jim qolgan mijoz guruhi."""
    from tests.test_name_check_digest import EXPERT_CARD, PDF, msg

    monkeypatch.setattr(collector, "load_seed", lambda: [])
    monkeypatch.setattr(collector, "_staff_ids", lambda kid: {KAPPAN, 1})
    chats = {
        GROUP: [msg(10, EXPERT_CARD.replace("Testmax | Bravo stroy", "Busrotest"), day=9),
                msg(20, "#tekshiruv Gamma nom", day=12)],
        -501: [msg(40, "", day=10, sender=KAPPAN, file=PDF)],
    }
    return FakeClient(chats, [SimpleNamespace(id=-501, name="Busrotest | Jon Branding", entity=-501)])


async def test_found_answer_is_remembered_when_the_chat_sinks(quiet_group, monkeypatch):
    async def reader(_userbot):
        return quiet_group

    monkeypatch.setattr(job, "pick_reader", reader)
    db = FakeDB()
    assert await job.run_name_check_digest(now=NOW, userbot=None, bot=FakeBot(), db=db)
    assert "exp:10" in await nd.get_done(db)
    quiet_group.dialogs = []  # guruh oxirgi chatlar roʻyxatidan tushib ketdi
    bot = FakeBot()
    assert await job.run_name_check_digest(now=NOW + timedelta(days=1), userbot=None, bot=bot, db=db)
    assert "Gamma nom" in bot.sent[0]["text"] and "Busrotest" not in bot.sent[0]["text"]


async def test_dialog_scan_goes_past_the_busiest_chats(quiet_group):
    seen = []
    original = quiet_group.iter_dialogs

    def spy(limit=None):
        seen.append(limit)
        return original(limit)

    quiet_group.iter_dialogs = spy
    await collector.pending_checks(quiet_group, GROUP, KAPPAN, NOW, {})
    assert seen == [collector.DIALOG_LIMIT] and collector.DIALOG_LIMIT >= 1500


async def test_reply_without_numbers_makes_oisha_check_itself(quiet_group, monkeypatch):
    async def reader(_userbot):
        return quiet_group

    monkeypatch.setattr(job, "pick_reader", reader)
    monkeypatch.setattr(h, "_is_authorized_staff", lambda user, is_admin: True)
    monkeypatch.setattr("src.time_utils.get_local_now", lambda: NOW)
    db = FakeDB()
    await nd.remember_message(db, GROUP, 555, ["exp:10", "req:20", "treq:999"])
    message = FakeMessage("Oʻzing aniqla qaysilarini tekshirib berdi")
    assert await h.handle_name_check_reply(message, db=db, is_admin=lambda uid: True) == "self_checked"
    assert message.replies == [
        "Oʻzim tekshirib chiqdim.\n✅ Javob berilgan: 1\n⏳ Javobi topilmadi: 2, 3\n"
        "Bulardan javob berilgani boʻlsa, raqamini yozing."
    ]
    assert set(await nd.get_done(db)) == {"exp:10"}


async def test_self_check_says_so_when_telegram_is_unreadable(monkeypatch):
    async def reader(_userbot):
        raise RuntimeError("flood wait")

    monkeypatch.setattr(job, "pick_reader", reader)
    monkeypatch.setattr(h, "_is_authorized_staff", lambda user, is_admin: True)
    db = FakeDB()
    await nd.remember_message(db, GROUP, 555, ["exp:10"])
    message = FakeMessage("Oʻzing tekshir")
    assert await h.handle_name_check_reply(message, db=db, is_admin=lambda uid: True) == "check_failed"
    assert "oʻqiy olmadim" in message.replies[0] and await nd.get_done(db) == {}


async def test_answer_in_one_group_closes_the_merged_copy(monkeypatch):
    async def pending(reader, group, kappan, now, done, answered=None):
        return [NameCheck("req:1", EXPERT, "Betora", "S", NOW)]

    async def group(reader, kappan, now, done, photos=None, answered=None):
        answered.add("treq:2")
        return []

    async def reader(_userbot):
        return object()

    monkeypatch.setattr(job, "pending_checks", pending)
    monkeypatch.setattr(job, "group_pending", group)
    monkeypatch.setattr(job, "pick_reader", reader)
    db = FakeDB()
    assert await job.recheck(db, ["req:1|treq:2", "req:3"], NOW) == [1]
    assert set(await nd.get_done(db)) == {"req:1", "treq:2"}


def test_untagged_new_name_or_photo_under_an_answer_is_its_own_request():
    answered = [m(37, SIGMONA, "#tekshiruv Betora"), m(39, KAPPAN, "Band ekan", reply=37, minutes=10)]
    reqs, waiting = _requests(answered + [m(46, SIGMONA, "Gammadex @kappan_kappayo", reply=39, minutes=60)])
    assert {r["anchor"]: r["name"] for r in reqs} == {37: "Betora", 46: "Gammadex"} and waiting == {46}
    logo = m(46, SIGMONA, "@kappan_kappayo", reply=39, minutes=60)
    logo.photo = True
    reqs, waiting = _requests(answered + [logo])
    assert {r["anchor"]: r["photos"] for r in reqs} == {37: [], 46: [46]} and waiting == {46}
    reqs, waiting = _requests(answered + [m(46, SIGMONA, "Qaysi klassda band? @kappan_kappayo", reply=39, minutes=60)])
    assert [r["name"] for r in reqs] == ["Betora"] and waiting == {37}


async def test_marks_survive_a_failed_read_and_parallel_writes():
    class SlowDB(FakeDB):
        broken = False

        async def get_state(self, k):
            if self.broken:
                raise RuntimeError("database is locked")
            value = dict(self.s.get(k) or {})
            await asyncio.sleep(0)
            return value

    db = SlowDB()
    await asyncio.gather(nd.mark_done(db, ["a"], "X", NOW), nd.mark_done(db, ["b"], "Y", NOW))
    assert set(await nd.get_done(db)) == {"a", "b"}
    db.broken = True
    with pytest.raises(RuntimeError):
        await nd.mark_done(db, ["c"], "Z", NOW)
    db.broken = False
    assert set(await nd.get_done(db)) == {"a", "b"}


async def test_self_check_reads_through_the_userbot_when_there_is_one(quiet_group, monkeypatch):
    used = []

    async def reader(userbot):
        used.append(userbot)
        return quiet_group

    monkeypatch.setattr(job, "pick_reader", reader)
    monkeypatch.setattr(h, "_is_authorized_staff", lambda user, is_admin: True)
    db = FakeDB()
    await nd.remember_message(db, GROUP, 555, ["exp:10"])
    await h.handle_name_check_reply(FakeMessage("tekshir"), db=db, is_admin=lambda uid: True, get_userbot=lambda: "userbot")
    assert used == ["userbot"]
