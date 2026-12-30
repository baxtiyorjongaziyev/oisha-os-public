"""Moliya guruhi kunlik hisobotidan fakt saldo olish testlari."""

from datetime import date
from types import SimpleNamespace

import pytest

from src.services.core.finance import daily_report_ingest as dri
from src.services.core.finance.balance_reconcile import JORIY_FIELD

SAMPLE = (
    "📊 Kunlik moliya — 24.11.2026\n"
    "Kirim P2P — 500 000\n"
    "Chiqim P2P — 120 000\n\n"
    "Kun oxiri pul:\n"
    "P2P — 142 068\n"
    "Naqd UZS — 0\n"
    "Naqd USD — 900$\n"
    "Bank — 4 384 599,9\n\n"
    "Nazorat: Bank ↔ Airtable farqi: 0\n"
)
OWNER = 111
MOLIYACHI = 7100000006
SPLIT = SAMPLE.replace("P2P — 142", "P2P TBC — 0\nP2P NBU — 142").replace(
    "Kirim P2P", "Kirim NBU"
).replace("Chiqim P2P", "Chiqim NBU").replace("Kun oxiri", "Sof cashflow: 380 000\nKun oxiri")


@pytest.fixture(autouse=True)
def _ids(monkeypatch):
    from src.settings import settings

    monkeypatch.setenv("MOLIYACHI_TELEGRAM_ID", str(MOLIYACHI))
    monkeypatch.setattr(settings, "OWNER_ID", OWNER, raising=False)


def test_parse_sample_only_end_of_day_section():
    r = dri.parse_daily_report(SAMPLE)
    assert r.report_date == date(2026, 11, 24)
    assert r.balances == {"P2P": 142_068, "Naqd UZS": 0, "Naqd USD": 900, "Bank": 4_384_599.9}


def test_parse_negative_balances_preserves_minus_sign():
    report = (
        "📊 Kunlik moliya — 24.11.2026\n\n"
        "Kun oxiri pul:\n"
        "Bank — -100\n"
        "P2P: -1 000\n"
        "Naqd USD — -900$\n"
        "Naqd UZS - -50\n"
    )
    r = dri.parse_daily_report(report)
    assert r.balances == {
        "Bank": -100.0,
        "P2P": -1000.0,
        "Naqd USD": -900.0,
        "Naqd UZS": -50.0,
    }


@pytest.mark.parametrize("raw,val", [
    ("142 068", 142_068), ("4 384 599,9", 4_384_599.9),
    ("900$", 900), ("1 500 000 soʻm", 1_500_000), ("abc", None),
])
def test_parse_amount(raw, val):
    assert dri.parse_amount(raw) == val


def test_mapping_covers_all_lines():
    assert set(dri.parse_daily_report(SAMPLE).balances) <= set(dri.ACCOUNT_MAP)
    assert dri.ACCOUNT_MAP["P2P"][0] == "recNtlN2Sj7LDtkMG"
    assert dri.ACCOUNT_MAP["Naqd USD"][1] == "USD"


def _records(p2p=142_068.0):
    vals = {"recNtlN2Sj7LDtkMG": p2p, "recHVOcCQkisfitiD": 4_384_599.9,
            "recTZ8GgVFBdZGf8s": 0, "recseGjV7hF4L1vl7": 900}
    vals["recq0KsnYhoiDqLIR"] = 0
    vals["rec2nqxFmK0Iu0eB8"] = 0
    names = ["P2P karta NBU", "Bank UZS", "Naqd UZS", "Naqd USD", "P2P karta TBC", "Korporativ karta"]
    return [{"id": k, "fields": {JORIY_FIELD: v, "Faol": True, "Hisob nomi": name,
            "Valyuta": "USD" if name == "Naqd USD" else "UZS", "Balansga olinmagan xatolar soni": 0}}
            for (k, v), name in zip(vals.items(), names)]


class _Store:
    def __init__(self, p2p=142_068.0):
        self.data: dict = {}
        self.p2p = p2p
        self.owner: list = []

    async def write(self, rid, fields):
        self.data[rid] = fields
        return True

    async def read(self):
        rows = _records(self.p2p)
        for row in rows:
            row["fields"].update(self.data.get(row["id"], {}))
        return rows, True

    async def transactions(self):
        return [{"id": k, "fields": {"Sana": "2026-11-24", "Turi": k, "Hisob": ["recNtlN2Sj7LDtkMG"],
                 k + " UZS": v, "Balans nazorati (11.10.2026 dan)": "OK"}}
                for k, v in (("Kirim", 500_000), ("Chiqim", 120_000))], True

    async def notify(self, text):
        self.owner.append(text)
        return True

    async def run(self, text=SPLIT, sender=MOLIYACHI, day=date(2026, 11, 25)):
        return await dri.ingest_daily_report(
            text, sender_id=sender, message_date=day,
            write=self.write, read_records=self.read, notify_owner=self.notify,
            read_transactions=self.transactions,
        )


@pytest.mark.asyncio
async def test_ingest_writes_and_reports_match():
    s = _Store()
    assert "5/5" in await s.run()
    f = s.data["recNtlN2Sj7LDtkMG"]
    assert f["Fakt saldo (hisob valyutasida)"] == 142_068
    assert f["Fakt saldo sanasi"] == "2026-11-24"
    assert f["Fakt saldo manbasi"] == dri.SOURCE_LABEL
    assert s.owner == []


@pytest.mark.asyncio
async def test_ingest_reports_diff_and_notifies_owner():
    s = _Store(p2p=-10_480_000.0)
    reply = await s.run()
    assert reply.startswith("⚠️ P2P NBU: Airtable") and "hisobot 142 068" in reply
    assert len(s.owner) == 1


@pytest.mark.asyncio
async def test_resend_last_wins():
    s = _Store()
    await s.run()
    await s.run(SPLIT.replace("142 068", "150 000"))
    assert s.data["recNtlN2Sj7LDtkMG"]["Fakt saldo (hisob valyutasida)"] == 150_000


@pytest.mark.asyncio
async def test_unauthorized_sender_ignored():
    s = _Store()
    assert await s.run(sender=999) is None
    assert s.data == {}


@pytest.mark.asyncio
async def test_legacy_combined_card_no_longer_unambiguous():
    s = _Store()
    assert "P2P TBC" in await s.run(SAMPLE)
    assert not s.data


@pytest.mark.asyncio
async def test_date_skew_warns_without_writing():
    s = _Store()
    reply = await s.run(day=date(2026, 11, 30))
    assert "Sanani tekshiring" in reply and s.data == {}


@pytest.mark.asyncio
async def test_handler_filters_group_and_replies(monkeypatch):
    from src.handlers import airtable_gap_handler as h
    from src.settings import settings

    monkeypatch.setattr(settings, "HISOBCHI_FINANCE_GROUP_ID", -1009000001010, raising=False)
    msg = SimpleNamespace(chat=SimpleNamespace(id=-1009000001010), text=SAMPLE)
    assert h.is_group_daily_report(msg)
    assert not h.is_group_daily_report(SimpleNamespace(chat=SimpleNamespace(id=-1), text=SAMPLE))


RULE_TEXT = (
    "📌 Qoida: moliyachi har kuni \"📊 Kunlik moliya\" hisobotini guruhga yozadi "
    "(\"Kun oxiri pul\" boʻlimi bilan). Bot qoldiqni Airtable ga yozadi."
)


def test_rule_text_is_not_report():
    assert not dri.is_daily_report(RULE_TEXT)
    assert dri.is_daily_report(SAMPLE)
    assert dri.is_daily_report("  \n" + SAMPLE)


@pytest.mark.asyncio
async def test_rule_text_gets_no_reply():
    s = _Store()
    assert await s.run(RULE_TEXT) is None
    assert s.data == {}


@pytest.mark.asyncio
async def test_header_without_section_warns():
    reply = await _Store().run("📊 Kunlik moliya — 24.11.2026\nKirim: 0")
    assert reply and "Kun oxiri pul" in reply


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", ["⚠️ P2P NBU: real difference", "✅ Airtable bilan mos", None])
async def test_daily_report_alert_only_goes_to_business_assistant(monkeypatch, reply):
    from unittest.mock import AsyncMock
    from src.handlers import airtable_gap_handler as h
    ingest = AsyncMock(return_value=reply)
    monkeypatch.setattr(dri, "ingest_daily_report", ingest)
    msg = SimpleNamespace(from_user=SimpleNamespace(id=OWNER), text=SPLIT, date=None,
                          reply=AsyncMock(), bot=SimpleNamespace(send_message=AsyncMock()))
    await h.handle_group_daily_report(msg)
    if reply and reply.startswith("⚠️"):
        msg.reply.assert_not_awaited()
        msg.bot.send_message.assert_awaited_once()
        assert msg.bot.send_message.call_args.kwargs["chat_id"] == -1009000001002
        assert reply in msg.bot.send_message.call_args.kwargs["text"]
    elif reply:
        msg.reply.assert_awaited_once_with(reply)
        msg.bot.send_message.assert_not_awaited()
    else:
        msg.reply.assert_not_awaited()
        msg.bot.send_message.assert_not_awaited()
    assert ingest.call_args.kwargs["notify_owner"] is None
