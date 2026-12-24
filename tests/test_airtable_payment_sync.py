import asyncio
from datetime import datetime

from src.services.core.crm import airtable_payment_sync as s
from src.services.core.crm.airtable_payment_report import split_report

# Sintetik test maʼlumotlari — haqiqiy yozuvlar emas.


def _rec(rid, date="2026-12-12", net=1_000_000, turi="Kirim", note="", projects=None):
    return {"id": rid, "fields": {
        s.TX_NAME: f"Kirim - test {rid}", s.TX_DATE: date, s.FIN_TURI: {"name": turi},
        s.FIN_NET: net, s.TX_NOTE: note, s.TX_PROJECT: [{"id": p} for p in (projects or [])],
    }}


class FakeDB:
    def __init__(self):
        self.claimed, self.state = set(), {}

    async def claim_job_run(self, job, key):
        if (job, key) in self.claimed:
            return False
        self.claimed.add((job, key))
        return True

    async def release_job_run(self, job, key):
        self.claimed.discard((job, key))

    async def get_state(self, key, default=None):
        return self.state.get(key, default)

    async def set_state(self, key, value):
        self.state[key] = value


def test_lead_ids_and_phones():
    note = "Mijoz: Gʻolib aka (aHouse), amoCRM lid 59900003. Tel +998 99 000 10 67, jami 10 000 000"
    assert s.lead_ids_in_text(note) == [59900003]
    assert s.phone_tails(note) == ["990001067"]
    assert s.phone_tails("Summa 13 963 000 + 10 037 000") == []
    assert s.lead_ids_in_text("Shartnoma: 11") == []
    # telefon maydonida 998 siz raqam ham olinadi, erkin izohda — yoʻq
    assert s.phone_tails("99 000-10-67", allow_local=True) == ["990001067"]
    assert s.phone_tails("+998 99 000 10 67", allow_local=True) == ["990001067"]
    assert s.phone_tails("99 000-10-67") == []


def test_tx_from_record_filters():
    start = "2026-12-11"
    assert s.tx_from_record(_rec("recAAAAAAAAAAAAAA1"), start)["net"] == 1_000_000
    assert s.tx_from_record(_rec("recAAAAAAAAAAAAAA2", turi="Chiqim"), start) is None
    assert s.tx_from_record(_rec("recAAAAAAAAAAAAAA3", net=0), start) is None  # faqat boj tranziti
    assert s.tx_from_record(_rec("recAAAAAAAAAAAAAA4", date="2026-12-01"), start) is None


def test_choose_lead_prefers_sales_pipeline():
    leads = [
        {"id": 1, "pipeline_id": 10947042, "updated_at": 900},
        {"id": 2, "pipeline_id": s.PIPELINE_ID, "updated_at": 100},
    ]
    assert s.choose_lead(leads)["id"] == 2
    assert s.choose_lead([]) is None
    # boshqa voronka — bogʻlanmaydi; telefon boʻyicha "Yopildi" lid ham olinmaydi
    assert s.choose_lead(leads[:1]) is None
    lost = [{"id": 3, "pipeline_id": s.PIPELINE_ID, "status_id": s.ST_LOST, "updated_at": 5}]
    assert s.choose_lead(lost) is None
    assert s.choose_lead(lost, allow_lost=True)["id"] == 3


def test_plan_actions_price_rules():
    tx = {"id": "recX", "name": "Kirim", "date": "2026-12-12", "net": 4_800_000}
    a = s.plan_actions(tx, {"id": 7, "price": 0, "status_id": 143, "pipeline_id": s.PIPELINE_ID})
    assert (a["price"], a["status_id"], a["paid_total"]) == (4_800_000, s.ST_WON, 4_800_000)
    # Oisha oldin 4.8 mln yozgan, endi qoldiq 200 ming — jami 5 mln
    b = s.plan_actions({**tx, "net": 200_000}, {"id": 7, "price": 4_800_000, "status_id": 142}, 4_800_000)
    assert (b["price"], b["status_id"]) == (5_000_000, None)
    # Sotuvchi shartnoma summasini qoʻlda yozgan — tegilmaydi
    c = s.plan_actions(tx, {"id": 8, "price": 25_000_000, "status_id": 142})
    assert c["price"] is None and "Airtable kirim" in c["note"]


def test_process_shadow_and_live(monkeypatch):
    txs = [s.tx_from_record(_rec(f"recAAAAAAAAAAAAAB{i}", note=n), "2026-12-11")
           for i, n in enumerate(["amoCRM lid 11111111", "amoCRM lid 11111111", "izohsiz"])]
    lead = {"id": 11111111, "price": 0, "status_id": 143, "pipeline_id": s.PIPELINE_ID}

    async def fake_find(amocrm, tx, phones):
        return dict(lead) if s.lead_ids_in_text(tx["note"]) else None

    applied = []

    async def fake_apply(amocrm, act):
        applied.append(act)
        return True

    async def fake_phones(ids):
        return {}

    monkeypatch.setattr(s, "find_lead", fake_find)
    monkeypatch.setattr(s, "apply_actions", fake_apply)
    monkeypatch.setattr(s, "fetch_project_phones", fake_phones)
    db = FakeDB()

    done, unmatched = asyncio.run(s._process(None, db, txs, "shadow"))
    assert len(done) == 2 and len(unmatched) == 1 and not applied and not db.state
    # shadow ikkinchi marta koʻrsatmaydi
    assert asyncio.run(s._process(None, db, txs, "shadow"))[0] == []

    done, unmatched = asyncio.run(s._process(None, db, txs, "live"))
    assert [a["price"] for a in applied] == [1_000_000, 2_000_000]
    assert db.state[f"{s.STATE_PAID}11111111"] == 2_000_000
    assert asyncio.run(s._process(None, db, txs, "live"))[0] == []  # qayta yozilmaydi


def test_process_seller_price_and_errors(monkeypatch):
    txs = [s.tx_from_record(_rec(f"recAAAAAAAAAAAAAC{i}", note="amoCRM lid 22222222"), "2026-12-11")
           for i in range(2)]
    seller_lead = {"id": 22222222, "price": 1_000_000, "status_id": 142, "pipeline_id": s.PIPELINE_ID}
    calls = {"n": 0}

    async def fake_find(amocrm, tx, phones):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("amoCRM vaqtincha ishlamayapti")
        return dict(seller_lead)

    async def ok(*a, **k):
        return True

    async def no_phones(ids):
        return {}

    monkeypatch.setattr(s, "find_lead", fake_find)
    monkeypatch.setattr(s, "apply_actions", ok)
    monkeypatch.setattr(s, "fetch_project_phones", no_phones)
    db = FakeDB()
    done, _ = asyncio.run(s._process(None, db, txs, "live"))
    # birinchisi xato — claim boʻshatildi, ikkinchisi: summa sotuvchiniki, jami saqlanmaydi
    assert len(done) == 1 and done[0][1]["price"] is None and not db.state
    assert (s.JOB_TX, txs[0]["id"]) not in db.claimed


def test_format_report():
    tx = {"id": "recX", "name": "Kirim - Palma", "date": "2026-12-12", "net": 5_000_000}
    act = {"lead_id": 5, "price": 5_000_000, "status_id": 142}
    txt = s.format_report([(tx, act)], [tx], "shadow")
    assert "shadow" in txt and "Bitimi topilmadi: 1" in txt and "5 000 000" in txt
    assert "hech narsa yozilmadi" in txt and "faqat reja" in txt
    assert "hech narsa yozilmadi" not in s.format_report([(tx, act)], [], "live")
    bad = s.format_report([], [{**tx, "name": "<b>A&B"}], "live")
    assert "&lt;b&gt;A&amp;B" in bad
    chunks = split_report("\n".join(["x" * 50] * 200), limit=1000)
    assert len(chunks) > 1 and all(len(c) <= 1000 for c in chunks)


def test_run_respects_mode_and_hour(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("sinxron ishga tushmasligi kerak edi")

    monkeypatch.setattr(s, "fetch_transactions", boom)
    # off — SYNC_HOUR da ham ishlamaydi; ertalab va tinch soatlarda (23:00) ham
    for hour, mode in ((s.SYNC_HOUR, "off"), (10, "live"), (s.QUIET_HOUR, "live")):
        now = datetime(2026, 12, 12, hour, 0)
        assert asyncio.run(s.run_payment_sync(None, FakeDB(), None, now, mode=mode))["done"] == 0
