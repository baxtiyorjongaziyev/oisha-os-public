"""Kanal tarqatish: tur, reja, takrorlamaslik, FloodWait, tasdiq. Tarmoqsiz."""
import asyncio
from types import SimpleNamespace as NS

import pytest
from telethon.errors import FloodWaitError, PeerFloodError

from src.handlers import kanal_tarqatish as h
from src.services.core.tarqatish import mavzu as mz
from src.services.core.tarqatish import reja as r
from src.services.core.tarqatish import yuborish as y

KANAL = r.SHAXSIY_KANAL
GURUHLAR = [(-1001, 6, "A"), (-1002, None, "B")]


def msg(text="Matn", **kw):
    return NS(message=text, **kw)


class Client:
    def __init__(self, tarix=None, xatolar=None):
        self.tarix, self.xatolar, self.yuborilgan = tarix or {}, xatolar or [], []

    async def iter_messages(self, chat, limit, search=None):
        for m in self.tarix.get(chat, []):
            yield m

    async def get_input_entity(self, peer):
        return peer

    async def __call__(self, request):
        if self.xatolar:
            raise self.xatolar.pop(0)
        self.yuborilgan.append((request.to_peer, request.top_msg_id, request.id, request.random_id))


class DB:
    def __init__(self):
        self.data = {}

    async def get_state(self, key, default=None):
        return self.data.get(key, default)

    async def set_state(self, key, value):
        self.data[key] = value


async def _noop(*args):
    return None


@pytest.mark.parametrize("tur, soni", [("video", 16), ("keys", 15), ("matn", 6), ("shaxsiy", 0)])
def test_reja_soni(tur, soni):
    assert len(r.reja(tur, r.qoidalar())) == soni


def test_turi():
    assert r.turi(KANAL, [msg(video=1)]) == "video"
    assert r.turi(KANAL, [msg(video_note=1, video=1)]) == "shaxsiy"
    assert r.turi(KANAL, [msg("", photo=1)]) == "shaxsiy"
    assert r.turi(KANAL, [msg(photo=1)]) == "matn"
    assert r.turi(r.AGENTLIK_KANALI, [msg("", photo=1), msg("Keys", photo=1)]) == "keys"


def test_karta_tugmalari_64_baytdan_oshmaydi():
    _, tugmalar = r.karta(r.AGENTLIK_KANALI, 999_999, "keys", r.qoidalar())
    assert all(len(d.encode()) <= 64 for qator in tugmalar for _, d in qator)


async def test_tolqin_topic_va_takrorlamaslik():
    eski = NS(fwd_from=NS(channel_post=5, from_id=NS(channel_id=9000001017)))
    client = Client(tarix={-1002: [eski]})
    holat = {"kanal": KANAL, "ids": [5]}
    await y.tolqin(client, holat, GURUHLAR, _noop, sleep=_noop)
    assert [(c, t) for c, t, _, _ in client.yuborilgan] == [(-1001, 6)]
    assert holat["natija"] == {"-1001": "yuborildi", "-1002": "avvaldan"}
    await y.tolqin(client, holat, GURUHLAR, _noop, sleep=_noop)
    assert len(client.yuborilgan) == 1


async def test_floodwait_kutadi_yoki_toxtaydi():
    pauzalar = []

    async def sleep(s):
        pauzalar.append(s)

    client = Client(xatolar=[FloodWaitError(None, capture=30)])
    holat = await y.tolqin(client, {"kanal": KANAL, "ids": [5]}, GURUHLAR, _noop, sleep=sleep)
    assert holat["status"] == "tugadi" and pauzalar[0] == 35 and len(client.yuborilgan) == 2

    client = Client(xatolar=[FloodWaitError(None, capture=4000)])
    holat = await y.tolqin(client, {"kanal": KANAL, "ids": [5]}, GURUHLAR, _noop, sleep=_noop)
    assert holat["status"] == "toxtadi" and not client.yuborilgan
    assert "FloodWait 4000s" in y.hisobot(holat, GURUHLAR)


async def test_bitta_guruh_xatosi_qolganini_toxtatmaydi():
    client = Client(xatolar=[ValueError("yoʻq")])
    holat = await y.tolqin(client, {"kanal": KANAL, "ids": [5]}, GURUHLAR, _noop, sleep=_noop)
    assert holat["natija"] == {"-1001": "xato: ValueError", "-1002": "yuborildi"}


async def test_post_avtomatik_va_kuniga_bitta_tolqin(monkeypatch):
    db, xabarlar, yurgan = DB(), [], []

    async def egasiga(text, tugmalar=None):
        xabarlar.append(text)

    async def yurgiz(key, holat):
        yurgan.append(key)
        h._ishlayotgan.discard(key)

    monkeypatch.setattr(h, "_db", lambda: db)
    monkeypatch.setattr(h, "_egasiga", egasiga)
    monkeypatch.setattr(h, "_yurgiz", yurgiz)

    async def mos(matn):
        return True, ""

    monkeypatch.setattr(h, "mavzu_tekshir", mos)
    fon = []
    monkeypatch.setattr(h, "_avto", lambda kanal, msg_id: fon.append(msg_id) or _noop())
    for msg_id in (7, 7, 8):
        event = NS(chat_id=KANAL, id=msg_id, message=msg(id=msg_id, grouped_id=None, video=1))
        await h.kanal_post_handler(event)
    assert len(xabarlar) == 2 and not yurgan and fon == [7, 8]

    assert (await h.amal("ok", KANAL, 7))[0].startswith("Boshlandi")
    assert "Ertaga" in (await h.amal("ok", KANAL, 8))[0]
    await h.amal("no", KANAL, 8)
    assert (await h.amal("ok", KANAL, 8))[0] == "Bu post yopilgan"
    await asyncio.sleep(0)
    assert yurgan == [r.kalit(KANAL, 7)]


@pytest.mark.parametrize(
    "status, post, soni", [("kutmoqda", True, 1), ("bekor", True, 0), ("kutmoqda", False, 0)]
)
async def test_avto_yuboradi_toxtatilsa_yoki_oʻchirilsa_yoʻq(monkeypatch, status, post, soni):
    db, bosildi = DB(), []
    db.data[r.kalit(KANAL, 7)] = {"tur": "video", "status": status, "mos": True}

    async def amal(*args):
        bosildi.append(args)
        return "Boshlandi", None

    async def get_messages(kanal, ids):
        return post or None

    monkeypatch.setattr(h, "_db", lambda: db)
    monkeypatch.setattr(h, "amal", amal)
    monkeypatch.setattr(h, "KUTISH_DAQIQA", 0)
    monkeypatch.setattr(h.app_ctx, "client", NS(get_messages=get_messages))
    await h._avto(KANAL, 7)
    assert len(bosildi) == soni


async def test_yuborish_paytida_toxtatiladi_va_peerflood_yopiladi():
    client = Client()
    holat = await y.tolqin(
        client, {"kanal": KANAL, "ids": [5]}, GURUHLAR, _noop, sleep=_noop,
        toxtatildi=lambda: bool(client.yuborilgan),
    )
    assert holat["status"] == "bekor" and len(client.yuborilgan) == 1

    client = Client(xatolar=[PeerFloodError(None)])
    holat = await y.tolqin(client, {"kanal": KANAL, "ids": [5]}, GURUHLAR, _noop, sleep=_noop)
    assert holat["status"] == "bekor" and not client.yuborilgan


async def test_restartdan_keyin_tiklaydi(monkeypatch):
    db, avto, davom = DB(), [], []
    db.data[h.FAOL_KALIT] = [[KANAL, 7], [KANAL, 8]]
    db.data[r.kalit(KANAL, 7)] = {"status": "kutmoqda"}
    db.data[r.kalit(KANAL, 8)] = {"status": "yuborilmoqda"}

    async def amal(*args):
        davom.append(args)

    monkeypatch.setattr(h, "_db", lambda: db)
    monkeypatch.setattr(h, "amal", amal)
    monkeypatch.setattr(h, "TIKLASH_SEK", 0)
    monkeypatch.setattr(h, "_avto", lambda kanal, msg_id: avto.append(msg_id) or _noop())
    await h._tiklash()
    assert avto == [7] and davom == [("ok", KANAL, 8)]


def _router(monkeypatch, javob):
    async def generate_text(prompt, **kw):
        if isinstance(javob, Exception):
            raise javob
        return NS(text=javob)

    monkeypatch.setattr(mz, "get_free_ai_router", lambda: NS(generate_text=generate_text))


@pytest.mark.parametrize("javob, mos", [
    ("MOS\nbrend haqida", True),
    ("MOS_EMAS\nshaxsiy hikoya", False),
    ("NOANIQ", False),
    ("Bu post MOS", False),
    ("", False),
    (RuntimeError("limit"), False),
])
async def test_mavzu_faqat_aniq_mos_oʻtadi(monkeypatch, javob, mos):
    _router(monkeypatch, javob)
    assert (await mz.mavzu_tekshir("Matn"))[0] is mos


@pytest.mark.parametrize("javob, soni", [("MOS", 1), ("MOS_EMAS\nshaxsiy video", 0), (ValueError(), 0)])
async def test_avto_faqat_mos_postni_yuboradi_limit_band_boʻlmaydi(monkeypatch, javob, soni):
    db, xabarlar, yurgan = DB(), [], []

    async def egasiga(text, tugmalar=None):
        xabarlar.append((text, tugmalar))

    async def yurgiz(key, holat):
        yurgan.append(key)
        h._ishlayotgan.discard(key)

    async def get_messages(kanal, ids):
        return True

    _router(monkeypatch, javob)
    monkeypatch.setattr(h, "_db", lambda: db)
    monkeypatch.setattr(h, "_egasiga", egasiga)
    monkeypatch.setattr(h, "_yurgiz", yurgiz)
    monkeypatch.setattr(h, "KUTISH_DAQIQA", 0)
    monkeypatch.setattr(h.app_ctx, "client", NS(get_messages=get_messages))
    db.data[r.kalit(KANAL, 7)] = {"tur": "video", "status": "kutmoqda", "matn": "Video"}
    await h._avto(KANAL, 7)
    await asyncio.sleep(0)
    assert len(yurgan) == soni
    assert any(k.startswith("tarqatish:kun:") for k in db.data) is bool(soni)
    if not soni:
        text, tugmalar = xabarlar[0]
        assert "Avtomatik yuborilmaydi" in text and tugmalar[0][0][1].startswith("tarq:ok")
        assert (await h.amal("ok", KANAL, 7))[0].startswith("Boshlandi")


async def test_bir_xil_matn_qayta_yuborilmaydi():
    matn = "Master Mould plastik sanoati uchun metall qoliplar ishlab chiqaradi."
    eski = NS(fwd_from=None, message=matn.upper() + " 👇")
    client = Client(tarix={-1001: [eski]})
    holat = await y.tolqin(
        client, {"kanal": KANAL, "ids": [9], "matn": matn}, GURUHLAR, _noop, sleep=_noop
    )
    assert holat["natija"] == {"-1001": "avvaldan", "-1002": "yuborildi"}
