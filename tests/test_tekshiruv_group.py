from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from src.services.core.name_checks import job
from src.services.core.name_checks import tekshiruv_group as tg
from src.services.core.name_checks.models import EXPERT, GENERAL, NameCheck

KAPPAN, SIGMONA, TETAMURA = 7100000004, 7100000002, 7100000001
STAFF = {KAPPAN, SIGMONA, TETAMURA}
T0 = datetime(2026, 12, 16, 6, 50, tzinfo=timezone.utc)


def m(mid, sender, text, reply=870, minutes=0):
    return SimpleNamespace(
        id=mid, sender_id=sender, message=text, date=T0 + timedelta(minutes=minutes),
        reply_to=SimpleNamespace(reply_to_msg_id=reply) if reply else None, document=None, file=None,
    )


def names(requests):
    return {r["anchor"]: r["name"] for r in requests}


def test_split_request_is_one_and_colon_tag_is_read():
    msgs = [
        m(2658, SIGMONA, "#tekshiruv:Nora lux"),
        m(2659, SIGMONA, "Ассалам алейкум\nФаолият: пастел савдо\n@kappan_kappayo", reply=2658),
    ]
    reqs = tg.build_requests(msgs, STAFF, KAPPAN, "kappan_kappayo")
    assert names(reqs) == {2658: "Nora lux"}
    assert reqs[0]["members"] == {2658, 2659}


def test_mention_formats_and_forwarded_name():
    msgs = [
        m(2638, TETAMURA, "Brend nom: Chicita ayollar va bolalar massaji \n\nFaoliyat: massaj \n\nEkspert: @kappan_kappayo"),
        m(2639, TETAMURA, "Faoliyat: servis | santexnika \nnom: ecosantich \n@kappan_kappayo", minutes=1),
        m(2633, SIGMONA, "GoWay logistik Platforma uchun\nQaysi klasslar kerak\n\n@kappan_kappayo", minutes=2),
        m(2649, TETAMURA, "Soro", minutes=3),
        m(2650, TETAMURA, "Konditer maxsulotlari", minutes=3),
        m(2653, TETAMURA, "@kappan_kappayo", reply=2649, minutes=4),
        m(2655, TETAMURA, "Bularga qaysi taklifni qoʻshsak boladi", reply=2612, minutes=5),
        m(2640, KAPPAN, "Bo'sh ekan @kappan_kappayo", reply=2638, minutes=6),
    ]
    reqs = tg.build_requests(msgs, STAFF, KAPPAN, "kappan_kappayo")
    assert names(reqs) == {
        2638: "Chicita ayollar va bolalar massaji", 2639: "ecosantich",
        2633: "GoWay logistik Platforma uchun", 2649: "Soro",
    }


def test_answered_through_reply_chain():
    msgs = [
        m(2658, SIGMONA, "#tekshiruv Nora lux"),
        m(2659, SIGMONA, "Faoliyat: savdo @kappan_kappayo", reply=2658, minutes=1),
        m(2660, KAPPAN, "Bo'sh ekan", reply=2659, minutes=30),
        m(2661, SIGMONA, "#tekshiruv Dempin", minutes=40),
        m(2662, KAPPAN, "ovozli", reply=870, minutes=41),  # boʻlimning oʻziga: javob emas
    ]
    reqs = tg.build_requests(msgs, STAFF, KAPPAN, "kappan_kappayo")
    assert tg.answered_anchors(msgs, reqs, KAPPAN) == {2658}


async def test_group_pending_builds_links(monkeypatch):
    msgs = [m(2661, SIGMONA, "#tekshiruv Dempin"), m(2670, SIGMONA, "eski", minutes=-60 * 24 * 20)]

    class Client:
        async def iter_messages(self, chat, limit):
            assert chat == tg.TEKSHIRUV_GROUP_ID
            for msg in sorted(msgs, key=lambda x: x.date, reverse=True):
                yield msg

    import src.services.core.name_checks.collector as collector

    monkeypatch.setattr(collector, "_staff_ids", lambda kappan_id: STAFF)
    monkeypatch.setattr(collector, "_sender_label", lambda sid, fb: "Sigmona")
    items = await tg.group_pending(Client(), KAPPAN, T0 + timedelta(hours=1), {})
    assert [(i.key, i.name, i.link) for i in items] == [
        ("treq:2661", "Dempin", "https://t.me/c/9000001016/2661")]
    assert await tg.group_pending(Client(), KAPPAN, T0 + timedelta(hours=1), {"treq:2661": {}}) == []


def test_merge_keeps_oldest_of_same_name():
    a = NameCheck("req:1", GENERAL, "Nora Lux", "R", T0)
    b = NameCheck("treq:2", GENERAL, "nora lux", "R", T0 + timedelta(hours=1))
    c = NameCheck("treq:3", GENERAL, tg.UNNAMED, "R", T0)
    d = NameCheck("treq:4", GENERAL, tg.UNNAMED, "R", T0)
    e = NameCheck("exp:5", EXPERT, "Nora Lux", "R", T0)
    keys = {i.key for i in tg.merge_unique([a, e], [b, c, d])}
    assert keys == {"req:1|treq:2", "treq:3", "treq:4", "exp:5"}


def test_untagged_continuation_fills_name():
    msgs = [
        m(10, SIGMONA, "@kappan_kappayo"),
        m(11, SIGMONA, "Nom: Nora Lux\nFaoliyat: savdo", reply=10, minutes=2),
        m(12, KAPPAN, "Bo'sh", reply=11, minutes=20),
    ]
    reqs = tg.build_requests(msgs, STAFF, KAPPAN, "kappan_kappayo")
    assert names(reqs) == {10: "Nora Lux"} and reqs[0]["members"] == {10, 11}
    assert tg.answered_anchors(msgs, reqs, KAPPAN) == {10}


async def test_marking_merged_item_done_covers_both_groups():
    from src.services.core.name_checks import digest as nd

    a = NameCheck("req:1", GENERAL, "Nora Lux", "R", T0)
    b = NameCheck("treq:2", GENERAL, "nora lux", "R", T0 + timedelta(hours=1))
    merged = tg.merge_unique([a], [b])
    assert [i.key for i in merged] == ["req:1|treq:2"]

    class DB:
        def __init__(self):
            self.state = {}

        async def get_state(self, key):
            return self.state.get(key)

        async def set_state(self, key, value):
            self.state[key] = value

    db = DB()
    await nd.mark_done(db, [merged[0].key], "Kappanboy", T0)
    done = await nd.get_done(db)
    assert "req:1" in done and "treq:2" in done
