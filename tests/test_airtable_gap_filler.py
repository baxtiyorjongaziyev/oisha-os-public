"""Airtable boʻsh maydonlarni bittama-bitta soʻrab toʻldirish testlari."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.handlers import airtable_gap_handler as handler
from src.services.core.finance import airtable_gap_filler as gf


class _FakeDb:
    def __init__(self):
        self.state = {}

    async def get_state(self, key, default=None):
        return self.state.get(key, default)

    async def set_state(self, key, value):
        self.state[key] = value


def test_find_next_gap_prioritizes_stale_hisob_then_transactions():
    hisoblar = [
        {"id": "recH1", "fields": {"Faol": True, "Hisob nomi": "Bank UZS", "Valyuta": "UZS", "Fakt saldo sanasi": "2026-10-10"}},
    ]
    txs = [
        {"id": "recT1", "fields": {"Tranzaksiya": "Sharq", "Sana": "2026-11-20", "Turi": "Kirim"}},
    ]
    assert gf.find_next_gap(txs, hisoblar, "2026-11-23").table == "Tranzaksiyalar"
    p1 = gf.find_next_gap(txs, hisoblar, "2026-11-23", ask_fakt_saldo=True)
    assert p1 is not None and p1.table == "Hisoblar" and p1.field == "Fakt saldo"

    p2 = gf.find_next_gap(txs, hisoblar, "2026-11-23", skipped={"recH1:Fakt saldo"}, ask_fakt_saldo=True)
    assert p2 is not None and p2.table == "Tranzaksiyalar" and p2.field == "Loyiha"
    assert gf.find_next_gap(txs, hisoblar, "2026-11-23", skipped={"recT1:Loyiha"}) is None


def test_missing_report_month_column_is_never_reported():
    """Jadvalda "Hisobot oyi" ustuni yoʻq: oyni Airtable avtomatikasi oʻzi bogʻlaydi."""
    txs = [
        {"id": "recC1", "fields": {"Tranzaksiya": "Taksi", "Sana": "2026-11-20", "Turi": "Chiqim"}},
        {"id": "recK1", "fields": {"Tranzaksiya": "Logo", "Sana": "2026-11-20", "Turi": "Kirim", "Loyiha": ["recP"]}},
    ]
    assert gf.collect_gaps(txs) == []
    assert gf.find_next_gap(txs, [], "2026-11-23") is None


@pytest.mark.asyncio
async def test_apply_answer_validates_and_patches_airtable(monkeypatch):
    patched = []

    class _Sync:
        def __init__(self, table_name):
            self.table_name = table_name

        def update_project_fields(self, rid, fields):
            patched.append((self.table_name, rid, fields))
            return True

    monkeypatch.setattr("src.services.core.airtable_sync.AirtableSync", _Sync)

    ok, msg = await gf.apply_answer(
        {"table": "Hisoblar", "record_id": "recH1", "title": "Bank UZS", "field": "Fakt saldo"},
        "not-a-number",
        actor_label="@epsigul",
        today_iso="2026-11-23",
    )
    assert ok is False and "Raqam" in msg

    ok2, msg2 = await gf.apply_answer(
        {"table": "Hisoblar", "record_id": "recH1", "title": "Bank UZS", "field": "Fakt saldo"},
        "9 000 000",
        actor_label="@epsigul",
        today_iso="2026-11-23",
    )
    assert ok2 is True and "saqlandi" in msg2
    assert patched == [(
        "Hisoblar",
        "recH1",
        {
            "Fakt saldo (hisob valyutasida)": 9000000.0,
            "Fakt saldo sanasi": "2026-11-23",
            "Fakt saldo manbasi": "Telegram /toldir (@epsigul)",
        },
    )]


@pytest.mark.asyncio
async def test_toldir_command_and_text_reply_flow(monkeypatch):
    db = _FakeDb()
    monkeypatch.setattr(gf, "is_authorized_filler", lambda uid: uid == 100000001)
    monkeypatch.setattr(handler, "is_authorized_filler", lambda uid: uid == 100000001)

    prompts = iter([
        gf.GapPrompt("Hisoblar", "recH1", "Bank UZS", "Fakt saldo", "Saldoni yozing:"),
        None,
    ])
    monkeypatch.setattr(handler, "next_gap_for_user", AsyncMock(side_effect=lambda *_: next(prompts)))
    monkeypatch.setattr(handler, "apply_answer", AsyncMock(return_value=(True, "✅ Saqlandi")))

    answers = []

    class _Msg:
        chat = SimpleNamespace(type="private")
        from_user = SimpleNamespace(id=100000001, username="baxti")
        text = "/toldir"

        async def answer(self, text, **kw):
            answers.append(text)

    await handler.handle_toldir_command(_Msg(), db=db)
    assert answers == ["Saldoni yozing:"]
    assert db.state[f"{gf.SESSION_KEY_PREFIX}100000001"]["record_id"] == "recH1"

    _Msg.text = "9000000"
    await handler.handle_gap_text_reply(_Msg(), db=db)
    assert answers == ["Saldoni yozing:", "✅ Saqlandi", "🎉 Barcha tekshirilgan boʻsh maydonlar toʻldirildi!"]


def test_toldir_is_owner_only(monkeypatch):
    from src.settings import settings

    monkeypatch.setattr(settings, "OWNER_ID", 100000001, raising=False)
    monkeypatch.setenv("MOLIYACHI_TELEGRAM_ID", "7100000006")
    assert gf.is_authorized_filler(100000001) is True
    assert gf.is_authorized_filler(7100000006) is False


def test_collect_errors_reasons_and_lookback():
    txs = [
        {"id": "recA", "fields": {"Tranzaksiya": "900$ kartaga tushirildi", "Sana": "2026-11-24",
                                  "Turi": "Chiqim", "Summa": 900, "Hisob": ["h"], "Nazorat holati": "FAIL"}},
        {"id": "recB", "fields": {"Tranzaksiya": "USD tolov", "Sana": "2026-11-23", "Turi": "Kirim",
                                  "Summa": 5, "Hisob": ["h"], "Valyuta": "USD", "Nazorat holati": "FAIL"}},
        {"id": "recC", "fields": {"Tranzaksiya": "Transfer", "Sana": "2026-11-25", "Turi": "Transfer",
                                  "Hisob": ["h"], "P&L — Hisob nazorati": "XATO: moliya maydoni"}},
        {"id": "recOld", "fields": {"Tranzaksiya": "Eski", "Sana": "2026-08-01", "Nazorat holati": "FAIL"}},
        {"id": "recOk", "fields": {"Tranzaksiya": "OK", "Sana": "2026-11-25", "Nazorat holati": "OK"}},
    ]
    errs = {e.record_id: e.detail for e in gf.collect_errors(txs, "2026-11-25")}
    assert set(errs) == {"recA", "recB", "recC"}
    assert "Transfer" in errs["recA"]
    assert "kurssiz" in errs["recB"]
    assert "Summa" in errs["recC"] and "qabul" in errs["recC"]


@pytest.mark.asyncio
async def test_group_digest_sends_once_and_skips_hisoblar(monkeypatch):
    from datetime import datetime

    txs = [
        {"id": "recT1", "fields": {"Tranzaksiya": "Sharq", "Sana": "2026-11-20", "Turi": "Kirim"}},
        {"id": "recT2", "fields": {"Tranzaksiya": "Done", "Sana": "2026-11-20", "Turi": "Chiqim"}},
    ]
    claimed: set = set()
    sent: list = []

    async def read():
        return txs, True

    async def send_group(text):
        sent.append(text)
        return True

    async def claim(key, day):
        if (key, day) in claimed:
            return False
        claimed.add((key, day))
        return True

    async def release(key, day):
        claimed.discard((key, day))

    now = datetime(2026, 11, 25, 10, 0)
    kw = dict(read_records=read, send_group=send_group, claim=claim, release=release)
    assert await gf.run_daily_group_digest(now, **kw) is True
    assert len(sent) == 1
    assert "Toʻldirilishi kerak" in sent[0] and "Loyiha" in sent[0]
    import re
    from urllib.parse import urlparse

    hrefs = [urlparse(u) for u in re.findall(r'href="([^"]+)"', sent[0])]
    assert hrefs and all(u.scheme == "https" and u.hostname == "airtable.com" for u in hrefs)
    assert any(u.path.endswith("/recT1") for u in hrefs) and "recT2" not in sent[0]
    assert "Fakt saldo" not in sent[0]

    assert await gf.run_daily_group_digest(now, **kw) is True
    assert len(sent) == 1  # takror yuborilmaydi

    assert await gf.run_daily_group_digest(datetime(2026, 11, 25, 23, 30), **kw) is False


@pytest.mark.asyncio
async def test_group_digest_releases_claims_on_send_failure():
    from datetime import datetime

    claimed: set = set()

    async def read():
        return [{"id": "recT1", "fields": {"Tranzaksiya": "X", "Sana": "2026-11-20", "Turi": "Kirim"}}], True

    async def send_group(text):
        return False

    async def claim(key, day):
        claimed.add(key)
        return True

    async def release(key, day):
        claimed.discard(key)

    ok = await gf.run_daily_group_digest(
        datetime(2026, 11, 25, 10, 0), read_records=read, send_group=send_group, claim=claim, release=release
    )
    assert ok is False and not claimed
