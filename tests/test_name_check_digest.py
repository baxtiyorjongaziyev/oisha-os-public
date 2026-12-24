"""Kappanboyga ertalabki nom tekshiruvlari roʻyxati: oʻqish, saralash, yuborish, belgilash.

Sintetik test maʼlumotlari: nomlar va xabar ID lari test uchun oʻylab topilgan.
"""
from datetime import datetime, timezone
from types import SimpleNamespace

from src.handlers import name_check_digest_reply as h
from src.services.core.name_checks import collector, digest as nd, job
from src.services.core.name_checks.models import EXPERT, GENERAL, NameCheck, expert_card, name_tokens, request_name

GROUP = -1009000001001
KAPPAN = 7100000004
NOW = datetime(2026, 12, 16, 9, 30, tzinfo=timezone.utc)

EXPERT_CARD = (
    "💰 TO’LOV TASDIQLASH\n\n📅 Sana: 14.12.2026\n💵 Summa (so’m): 880 000 sòm\n"
    "🏦 Qayerga tushdi: P2P\n👤 Mijoz / Loyiha: Testmax | Bravo stroy\n"
    "🧾 To’lov turi: ekspert tekshiruvi \n🙋 Sotuvchi: Tetamura \n📎 Chek: Tasdiqlang"
)
PATENT_CARD = EXPERT_CARD.replace("ekspert tekshiruvi", "Patent").replace("Testmax | Bravo stroy", "Alfa")


def msg(mid, text="", day=14, sender=1, reply_to=None, file=None):
    return SimpleNamespace(
        id=mid, message=text, date=datetime(2026, 12, day, 10, tzinfo=timezone.utc), sender_id=sender,
        reply_to=SimpleNamespace(reply_to_msg_id=reply_to) if reply_to else None,
        document=object() if file else None, file=file,
    )


PDF = SimpleNamespace(name="Busrotest - ekpsert tekshiruvi xulosasi.pdf", mime_type="application/pdf")
VOICE = SimpleNamespace(name=None, mime_type="audio/ogg")


class FakeClient:
    def __init__(self, chats, dialogs=()):
        self.chats, self.dialogs, self.calls = chats, list(dialogs), []

    async def iter_messages(self, chat, search=None, from_user=None, limit=None):
        self.calls.append((chat, search, from_user))
        for m in sorted(self.chats.get(chat, []), key=lambda m: m.date, reverse=True):
            text = m.message or ""
            if search and search.lower() not in text.lower():
                continue
            if from_user and m.sender_id != from_user:
                continue
            yield m

    async def iter_dialogs(self, limit=None):
        for d in self.dialogs:
            yield d


class FakeDB:
    def __init__(self):
        self.s = {}

    async def get_state(self, k):
        return self.s.get(k)

    async def set_state(self, k, v):
        self.s[k] = v


class FakeBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, **kw):
        self.sent.append(kw)
        return SimpleNamespace(message_id=555)


def test_expert_card_only_for_expert_payments():
    assert expert_card(EXPERT_CARD) == {"name": "Testmax | Bravo stroy", "seller": "Tetamura"}
    assert expert_card(PATENT_CARD) is None
    assert expert_card("oddiy xabar") is None


def test_request_name_and_tokens():
    assert request_name("#tekshiruv Delta Suite House\nizoh") == "Delta Suite House"
    assert request_name("#tekshiruv") is None
    assert name_tokens("Muhammad aka mussaf expert tekshiruv") == ["muhammad", "mussaf"]


def test_format_digest_order_numbers_and_links():
    items = [
        NameCheck("exp:1", EXPERT, "Testmax", "Tetamura", datetime(2026, 12, 14, tzinfo=timezone.utc), "https://t.me/c/1/1"),
        NameCheck("seed:a", GENERAL, "Delta <X>", "Sigmona", datetime(2026, 12, 8, tzinfo=timezone.utc)),
    ]
    text = nd.format_digest(items, NOW)
    assert text.startswith("@kappan_kappayo, bugun javob kutayotgan nomlar: 2 ta")
    assert '1. <a href="https://t.me/c/1/1">Testmax</a>. Tetamura, 14.12 dan, 2 kundan beri kutmoqda' in text
    assert "2. Delta &lt;X&gt;. Sigmona, 08.12 dan, 8 kundan beri kutmoqda" in text
    assert nd.format_digest([], NOW) is None


def test_parse_done_numbers():
    assert nd.parse_done_numbers("1, 3 va 3 bajarildi, 9", 4) == [1, 3]
    assert nd.parse_done_numbers("rahmat", 4) == []


async def test_pending_checks_filters_answered(monkeypatch):
    monkeypatch.setattr(collector, "load_seed", lambda: [
        NameCheck("seed:old", GENERAL, "Eski nom", "Tetamura", datetime(2026, 12, 8, tzinfo=timezone.utc)),
        NameCheck("seed:done", GENERAL, "Belgilangan", "Sigmona", datetime(2026, 12, 9, tzinfo=timezone.utc)),
    ])
    answered_card = EXPERT_CARD.replace("Testmax | Bravo stroy", "Busrotest")
    chats = {
        GROUP: [
            msg(10, EXPERT_CARD, day=14), msg(11, answered_card, day=9), msg(12, PATENT_CARD, day=13),
            msg(20, "#tekshiruv Gamma nom", day=12), msg(21, "#tekshiruv Javobli nom", day=11),
            # Oisha botining yoʻriqnomasi: soʻrov emas
            msg(22, "Qisqa yoʻriqnoma\n#tekshiruv Nom\nMasalan: #tekshiruv Surfa", day=13, sender=999),
            msg(30, "bo'sh chiqdi", day=12, sender=KAPPAN, reply_to=21),
        ],
        -501: [msg(40, "", day=10, sender=KAPPAN, file=PDF)],
        -502: [msg(41, "", day=15, sender=KAPPAN, file=VOICE), msg(42, "xulosa?", day=15, sender=777),
               msg(43, "Xulosa qachon chiqadi", day=15, sender=1)],
    }
    dialogs = [SimpleNamespace(id=-501, name="Busrotest | Jon Branding", entity=-501),
               SimpleNamespace(id=-502, name="Testmax | Jon Branding", entity=-502)]
    client = FakeClient(chats, dialogs)
    monkeypatch.setattr(collector, "_staff_ids", lambda hid: {KAPPAN, 1})
    pending = await collector.pending_checks(client, GROUP, KAPPAN, NOW, {"seed:done": {}})
    assert [p.key for p in pending] == ["exp:10", "seed:old", "req:20"]
    assert pending[0].link == "https://t.me/c/9000001001/10"


async def _no_group_items(*a, **k):
    return []


async def test_job_sends_once_per_day(monkeypatch):
    items = [NameCheck("exp:10", EXPERT, "Testmax", "Tetamura", datetime(2026, 12, 14, tzinfo=timezone.utc))]

    async def fake_pending(*a, **k):
        return items

    monkeypatch.setattr(job, "pending_checks", fake_pending)
    monkeypatch.setattr(job, "group_pending", _no_group_items)
    db, bot = FakeDB(), FakeBot()
    assert await job.run_name_check_digest(now=NOW, userbot=object(), bot=bot, db=db)
    assert not await job.run_name_check_digest(now=NOW, userbot=object(), bot=bot, db=db)
    assert len(bot.sent) == 1 and bot.sent[0]["message_thread_id"] == nd.KAPPANBOY_TOPIC_ID
    assert await nd.load_message(db, GROUP, 555) == {"keys": ["exp:10"]}
    early = NOW.replace(hour=8)
    assert not await job.run_name_check_digest(now=early, userbot=object(), bot=bot, db=FakeDB())


async def test_job_retries_after_send_failure(monkeypatch):
    async def fake_pending(*a, **k):
        return [NameCheck("exp:1", EXPERT, "X", "Y", NOW)]

    class BrokenBot:
        async def send_message(self, **kw):
            raise RuntimeError("network")

    monkeypatch.setattr(job, "pending_checks", fake_pending)
    monkeypatch.setattr(job, "group_pending", _no_group_items)
    db = FakeDB()
    assert not await job.run_name_check_digest(now=NOW, userbot=object(), bot=BrokenBot(), db=db)
    assert await job.run_name_check_digest(now=NOW, userbot=object(), bot=FakeBot(), db=db)


class FakeMessage:
    def __init__(self, text, uid=KAPPAN, reply_id=555):
        self.text, self.caption = text, None
        self.chat = SimpleNamespace(id=GROUP)
        self.reply_to_message = SimpleNamespace(message_id=reply_id)
        self.from_user = SimpleNamespace(id=uid, is_bot=False, first_name="Kappanboy", username="kappan_kappayo")
        self.replies = []

    async def reply(self, text, **kw):
        self.replies.append(text)


async def test_reply_marks_done(monkeypatch):
    monkeypatch.setattr(h, "_is_authorized_staff", lambda user, is_admin: user.id == KAPPAN)
    db = FakeDB()
    await nd.remember_message(db, GROUP, 555, ["exp:10", "seed:old", "req:20"])
    m = FakeMessage("1 va 3 javob berdim")
    assert await h.handle_name_check_reply(m, db=db, is_admin=lambda uid: False) == "marked"
    assert set(await nd.get_done(db)) == {"exp:10", "req:20"}
    assert m.replies == ["Belgilandi: 1, 3. Ertangi roʻyxatda chiqmaydi."]
    stranger = FakeMessage("2", uid=42)
    assert await h.handle_name_check_reply(stranger, db=db, is_admin=lambda uid: False) == "not_staff"
    other = FakeMessage("2", reply_id=999)
    assert await h.handle_name_check_reply(other, db=db, is_admin=lambda uid: False) == "ignored"


def test_result_message_rules():
    assert collector.is_result_message(msg(1, file=PDF))
    assert collector.is_result_message(msg(2, "Ekspert xulosasi natijasi chiqdi"))
    assert not collector.is_result_message(msg(3, file=VOICE))
    assert not collector.is_result_message(msg(4, "salom"))


def test_format_digest_caps_long_lists():
    items = [NameCheck(f"seed:{i}", GENERAL, f"Nom {i} " + "x" * 60, "Tetamura",
                       datetime(2026, 12, 1, tzinfo=timezone.utc)) for i in range(80)]
    text = nd.format_digest(items, NOW)
    assert len(text) < 4096 and "80 ta" in text and f"{nd.MAX_ITEMS}. " in text
    assert f"{nd.MAX_ITEMS + 1}. " not in text
    assert len(nd.shown_items(items)) == nd.MAX_ITEMS


async def test_stale_collecting_claim_can_retry(monkeypatch):
    db = FakeDB()
    key = f"{nd.SENT_PREFIX}{NOW:%Y-%m-%d}"
    db.s[key] = {"status": "collecting", "at": (NOW.replace(minute=0)).isoformat()}
    assert job._claimed(db.s[key], NOW.replace(minute=5))
    assert not job._claimed(db.s[key], NOW.replace(minute=20))
    assert job._claimed({"status": "sent"}, NOW)
