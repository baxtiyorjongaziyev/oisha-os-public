"""Synthetic cases for split cards and evidence-based daily report replies."""

from datetime import date
from unittest.mock import AsyncMock

import pytest

from src.services.core.finance import daily_report_ingest as dri
from src.services.core.finance.balance_reconcile import (
    FAKT_DATE_FIELD,
    FAKT_FIELD,
    JORIY_FIELD,
)

DAY = date(2026, 12, 19)
REPORT = (
    "📊 Kunlik moliya —  19.12.2026\n"
    "Kirim TBC: 0\nChiqim TBC: 350 000\n• Xarajat - 350 000\n"
    "Sof cashflow: - 350 000\n\nKun oxiri pul:\n"
    "P2P NBU — 100 200,45\nP2P TBC — 300 500.27\n"
    "Naqd UZS — 0\nNaqd USD — 0\nBank — 871,9\n\n"
    "Nazorat:\nBank ↔️ Airtable farqi: 0 soʻm\nBank — 0\n"
)
TBC = "recq0KsnYhoiDqLIR"
NBU = "recNtlN2Sj7LDtkMG"
BANK = "recHVOcCQkisfitiD"
KORP = "rec2nqxFmK0Iu0eB8"


def test_both_cards_are_parsed_before_control_block():
    r = dri.parse_daily_report(REPORT)
    assert r.balances == {"P2P NBU": 100_200.45, "P2P TBC": 300_500.27,
                          "Bank": 871.9, "Naqd UZS": 0, "Naqd USD": 0}


def test_partial_match_is_never_green():
    r = dri.parse_daily_report(REPORT)
    rows = [{"id": rid, "fields": {JORIY_FIELD: amount}} for rid, amount in (
        (BANK, 5423), ("recTZ8GgVFBdZGf8s", 0), ("recseGjV7hF4L1vl7", 0),
    )]
    reply, alert = dri.build_reconcile_reply(r, rows, dri.Ledger())
    assert alert and "✅" not in reply
    assert "551,10" in reply and "TBC" in reply and "NBU" in reply


def accounts():
    return [{"id": rid, "fields": {JORIY_FIELD: value, "Faol": True,
             "Hisob nomi": name, "Valyuta": name[-3:] if name == "Naqd USD" else "UZS",
             "Balansga olinmagan xatolar soni": 0}}
            for rid, name, value in (
                (NBU, "P2P karta NBU", 100_200.45), (TBC, "P2P karta TBC", 300_500.2700000001),
                (BANK, "Bank UZS", 871.9), ("recTZ8GgVFBdZGf8s", "Naqd UZS", 0),
                ("recseGjV7hF4L1vl7", "Naqd USD", 0), (KORP, "Korporativ karta", 0),
            )]


def expense(day="2026-12-19", card=TBC):
    return {"id": "test-" + day, "fields": {
        "Sana": day, "Turi": "Chiqim", "Hisob": [card], "Kirim UZS": 0, "Chiqim UZS": 350_000,
        "Balans nazorati (11.10.2026 dan)": "OK", "Manba harakati (11.10+, valyutada)": -350_000,
        "Qabul harakati (11.10+, valyutada)": 0,
    }}


@pytest.fixture
def check(monkeypatch):
    monkeypatch.setattr(dri, "is_authorized_sender", lambda uid: uid == 123)
    rows = accounts()
    tx = [expense()]

    async def write(rid, fields):
        next(r for r in rows if r["id"] == rid)["fields"].update(fields)
        return True

    async def run(text=REPORT, **kwargs):
        return await dri.ingest_daily_report(
            text, sender_id=123, message_date=DAY, read_records=run.read,
            read_transactions=run.transactions, write=run.write, notify_owner=run.notify, **kwargs,
        )

    run.rows, run.tx = rows, tx
    run.write, run.notify = AsyncMock(side_effect=write), AsyncMock()
    run.read = AsyncMock(return_value=(rows, True))
    run.transactions = AsyncMock(return_value=(tx, True))
    return run


@pytest.mark.asyncio
async def test_receipt_visibility_precedes_balances_and_single_save(check, monkeypatch):
    from copy import deepcopy

    wait = AsyncMock(return_value={check.tx[0]["id"]})
    check.transactions.side_effect = [([], True), (check.tx, True)]
    stale = deepcopy(check.rows)
    stale[1]["fields"][JORIY_FIELD] += 350_000
    check.read.side_effect = [(stale, True), (check.rows, True)]
    monkeypatch.setattr(dri.asyncio, "sleep", AsyncMock())
    reply = await check(wait_receipts=wait)
    assert reply.startswith("✅")
    wait.assert_awaited_once_with(DAY)
    assert check.transactions.await_count == 2
    assert check.write.await_count == 5
    check.notify.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("ids", [None, {"not-visible"}])
async def test_unconfirmed_receipt_is_not_a_discrepancy_or_success(check, ids, monkeypatch):
    monkeypatch.setattr(dri.asyncio, "sleep", AsyncMock())
    reply = await check(wait_receipts=AsyncMock(return_value=ids))
    assert "tekshirilmadi" in reply and "topilmadi" not in reply and "✅" not in reply
    check.write.assert_not_awaited()
    check.read.assert_not_awaited()
    assert check.transactions.await_count == (0 if ids is None else 4)
    check.notify.assert_awaited_once()


@pytest.mark.asyncio
async def test_invalid_report_skips_gate_and_real_discrepancy_survives_wait(check):
    wait = AsyncMock(return_value={check.tx[0]["id"]})
    await check(REPORT.replace("19.12", "32.12"), wait_receipts=wait)
    wait.assert_not_awaited()
    check.rows[0]["fields"][JORIY_FIELD] += 5000
    reply = await check(wait_receipts=wait)
    assert "P2P NBU" in reply and "✅" not in reply
    check.notify.assert_awaited_once()


@pytest.mark.asyncio
async def test_edit_supersedes_a_report_still_waiting_for_the_same_receipt(check):
    import asyncio

    waiting, resume = asyncio.Event(), asyncio.Event()

    async def blocked(_day):
        waiting.set()
        await resume.wait()
        return set()

    first = asyncio.create_task(check(REPORT.replace("100 200,45", "0"), wait_receipts=blocked))
    await asyncio.wait_for(waiting.wait(), 2)
    latest = await asyncio.wait_for(check(wait_receipts=AsyncMock(return_value=set())), 2)
    resume.set()
    assert latest.startswith("✅") and await first is None
    assert check.write.await_count == 5
    check.notify.assert_not_awaited()


@pytest.mark.asyncio
async def test_verified_daily_totals_and_balances(check):
    reply = await check()
    assert reply.startswith("✅") and "5/5" in reply and "350 000" in reply
    assert check.rows[0]["fields"][FAKT_FIELD] == 100_200.45
    assert check.rows[1]["fields"][FAKT_FIELD] == 300_500.27
    check.notify.assert_not_awaited()


@pytest.mark.asyncio
async def test_missing_tx_and_small_bank_delta_both_reported(check):
    check.tx.clear()
    check.rows[2]["fields"][JORIY_FIELD] = 5423
    reply = await check()
    assert "✅" not in reply and "551,10" in reply and "350 000" in reply
    assert "topilmadi" in reply
    check.notify.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("old,new", [
    ("P2P TBC", "P2P karta X"), ("P2P TBC", "P2P NBU"), ("P2P TBC", "P2P"),
    ("P2P TBC — 300 500.27\n", ""), ("871,9", "nan"), ("871,9", "1.2.3"),
    ("19.12", "32.12"), ("871,9", "871,9\nBoshqa — 0"),
])
async def test_invalid_report_cannot_partially_write(check, old, new):
    assert "✅" not in await check(REPORT.replace(old, new))
    check.write.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["missing", "blank", "nonfinite", "renamed", "inactive",
                                  "currency", "failed", "future", "extra", "unposted"])
async def test_incomplete_source_cannot_confirm_or_write(check, mode):
    fields = check.rows[0]["fields"]
    if mode == "missing":
        check.rows.pop(0)
    elif mode == "extra":
        check.rows.append({"id": "extra", "fields": {"Faol": True}})
    elif mode == "failed":
        check.read.return_value = [], False
    else:
        field, value = {
            "blank": (JORIY_FIELD, None), "nonfinite": (JORIY_FIELD, float("nan")),
            "renamed": ("Hisob nomi", "P2P karta TBC"), "inactive": ("Faol", False),
            "currency": ("Valyuta", "USD"), "future": (FAKT_DATE_FIELD, "2026-12-20"),
            "unposted": ("Balansga olinmagan xatolar soni", 1),
        }[mode]
        fields[field] = value
    assert "✅" not in await check()
    check.write.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["unread", "wrong_card", "missing_net", "wrong_net",
                                  "failed_write", "no_persist", "duplicate", "no_date", "no_rows"])
async def test_no_success_with_incomplete_evidence(check, mode):
    text = REPORT
    if mode == "unread":
        check.transactions.return_value = [], False
    elif mode == "wrong_card":
        check.tx[0] = expense(card=NBU)
    elif mode == "missing_net":
        text = text.replace("Sof cashflow: - 350 000", "")
    elif mode == "wrong_net":
        text = text.replace("- 350 000\n\n", "- 351 001\n\n")
    elif mode in ("failed_write", "no_persist"):
        check.write = AsyncMock(return_value=mode == "no_persist")
    elif mode == "duplicate":
        check.tx.append(expense())
    elif mode == "no_date":
        del check.tx[0]["fields"]["Sana"]
    elif mode == "no_rows":
        check.tx.clear()
        text = text.replace("350 000", "0")
    reply = await check(text)
    assert "✅" not in reply and "bilan mos" not in reply
    check.notify.assert_awaited_once()


@pytest.mark.asyncio
async def test_later_expense_excluded_from_closing_balance(check):
    check.tx.append(expense(day="2026-12-20"))
    check.rows[1]["fields"][JORIY_FIELD] = -49_499.73
    assert (await check()).startswith("✅")


@pytest.mark.asyncio
async def test_changed_balance_at_readback_cannot_get_success(check):
    async def reread():
        if check.write.await_count:
            check.rows[0]["fields"][JORIY_FIELD] += 1001
        return check.rows, True

    check.read.side_effect = reread
    assert "✅" not in await check()


@pytest.mark.asyncio
async def test_no_inferred_historical_difference_if_transactions_unavailable(check):
    check.transactions.return_value = [], False
    check.rows[2]["fields"][JORIY_FIELD] = 5423
    reply = await check()
    assert "✅" not in reply and "448,90" not in reply
    check.write.assert_not_awaited()


@pytest.mark.asyncio
async def test_duplicate_net_rejected_and_dash_delimiter_supported(check):
    assert "✅" not in await check(REPORT.replace("Kun oxiri", "Sof cashflow TBC: 5\nKun oxiri"))
    assert "✅" in await check(REPORT.replace("Sof cashflow:", "Sof cashflow —"))


@pytest.mark.asyncio
async def test_bad_transfer_cannot_validate_zero_activity(check):
    check.tx[0]["fields"]["Turi"] = "Transfer"
    assert "✅" not in await check(REPORT.replace("350 000", "0"))


@pytest.mark.asyncio
async def test_later_internal_transfer_reversed_on_both_cards(check):
    transfer = expense(day="2026-12-20")
    transfer["fields"].update({"Turi": "Transfer", "Transfer — qabul qiluvchi hisob": [NBU],
                                "Qabul harakati (11.10+, valyutada)": 350_000})
    check.tx.append(transfer)
    check.rows[0]["fields"][JORIY_FIELD] += 350_000
    check.rows[1]["fields"][JORIY_FIELD] -= 350_000
    assert "✅" in await check()


@pytest.mark.asyncio
@pytest.mark.parametrize("last", [{}, {"records": [], "offset": "p2"}, {"records": None}])
async def test_incomplete_transaction_pagination_fails_closed(monkeypatch, last):
    from unittest.mock import Mock

    client = Mock()
    pages = [{"records": [expense()], "offset": "p2"}, last, {"records": []}]
    client._request.side_effect = [Mock(status_code=200, json=Mock(return_value=p)) for p in pages]
    monkeypatch.setattr("src.services.core.airtable_sync.AirtableSync", lambda **kw: client)
    assert await dri._read_transactions() == ([], False)
    assert client._request.call_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("amount,report_amount", [(583758, "583 757,43"), (2758672, "2 758 671,76")])
async def test_whole_som_rounding_does_not_trigger_alert(check, amount, report_amount):
    check.tx[0]["fields"]["Chiqim UZS"] = amount
    reply = await check(REPORT.replace("350 000", report_amount))
    assert reply.startswith("✅")
    check.notify.assert_not_awaited()


@pytest.mark.asyncio
async def test_rounding_tolerance_does_not_hide_real_balance_difference(check):
    check.rows[0]["fields"][JORIY_FIELD] = 129568
    check.rows[1]["fields"][JORIY_FIELD] = 300501
    check.rows[2]["fields"][JORIY_FIELD] = 5423
    reply = await check()
    assert "P2P NBU" in reply and "Bank" in reply and "P2P TBC" not in reply
    check.notify.assert_awaited_once()


def test_tolerance_is_a_thousand_soms_and_never_dollars():
    from decimal import Decimal as D
    from src.services.core.finance.daily_report_check import _matches_recorded_money as matches
    assert matches(D("423"), D("871.90"))
    assert matches(D("0"), D("1000")) and matches(D("1000"), D("0"))
    assert not matches(D("0"), D("1000.01"))
    assert not matches(D("1"), D("1.01"), "USD")


@pytest.mark.asyncio
async def test_small_bank_fee_does_not_alert_but_is_admitted(check):
    check.rows[2]["fields"][JORIY_FIELD] = 423
    reply = await check()
    assert reply.startswith("✅") and "1 000 soʻmgacha" in reply
    check.notify.assert_not_awaited()


def with_card(line):
    return REPORT.replace("871,9\n", f"871,9\n{line}\n")


def fund_card(check, amount, day="2026-12-19"):
    """Firma hisobidan korporativ kartaga oʻtkazma: Airtable ikkala qoldiqni ham oʻzgartirgan."""
    row = expense(day=day, card=BANK)
    row["id"] = "test-card"
    row["fields"].update({"Turi": "Transfer", "Transfer — qabul qiluvchi hisob": [KORP], "Chiqim UZS": 0,
                          "Manba harakati (11.10+, valyutada)": -amount, "Qabul harakati (11.10+, valyutada)": amount})
    check.tx.append(row)
    check.rows[-1]["fields"][JORIY_FIELD] = amount


@pytest.mark.asyncio
@pytest.mark.parametrize("line", ["Korporativ karta — 700 000", "Korporativ: 700 000", "TBC korporativ karta — 700 000 soʻm"])
async def test_corporate_card_balance_is_checked_and_saved(check, line):
    fund_card(check, 700_000)
    reply = await check(with_card(line))
    assert reply.startswith("✅") and "6/6" in reply
    assert "chiqim 350 000 soʻm" in reply  # oʻtkazma kunlik chiqimga qoʻshilmaydi
    assert check.rows[-1]["fields"][FAKT_FIELD] == 700_000
    check.notify.assert_not_awaited()


@pytest.mark.asyncio
async def test_money_on_an_unreported_corporate_card_is_pointed_out(check):
    fund_card(check, 700_000)
    reply = await check()
    assert "✅" not in reply and "Korporativ karta hisobotda yoʻq" in reply and "700 000" in reply
    assert FAKT_FIELD not in check.rows[-1]["fields"]  # yozilmagan qoldiq nol deb saqlanmaydi
    assert check.rows[2]["fields"][FAKT_FIELD] == 871.9
    check.notify.assert_awaited_once()


@pytest.mark.asyncio
async def test_card_funded_the_next_day_does_not_disturb_an_earlier_report(check):
    fund_card(check, 700_000, day="2026-12-20")
    check.rows[2]["fields"][JORIY_FIELD] = round(871.9 - 700_000, 2)
    reply = await check()
    assert reply.startswith("✅") and "5/5" in reply


@pytest.mark.asyncio
async def test_wrong_corporate_card_balance_is_a_discrepancy(check):
    fund_card(check, 700_000)
    reply = await check(with_card("Korporativ karta — 500 000"))
    assert "⚠️ Korporativ karta: Airtable 700 000 soʻm, hisobot 500 000 soʻm" in reply
    check.notify.assert_awaited_once()


CASH = "recTZ8GgVFBdZGf8s"
MISPLACED = REPORT.replace("Naqd UZS — 0", "Naqd UZS — 2 345 678,9").replace("871,9", "0")


def saved(check, rid):
    return next(r for r in check.rows if r["id"] == rid)["fields"].get(FAKT_FIELD)


@pytest.mark.asyncio
async def test_bank_money_on_the_cash_line_goes_to_bank(check):
    check.rows[2]["fields"][JORIY_FIELD] = 2_345_678.9
    reply = await check(MISPLACED)
    assert reply.startswith("✅") and "«Bank»ka yozdim: 2 345 678,90 soʻm" in reply
    assert (saved(check, BANK), saved(check, CASH)) == (2_345_678.9, 0)
    check.notify.assert_not_awaited()


@pytest.mark.asyncio
async def test_correct_report_is_saved_as_written(check):
    check.rows[2]["fields"][JORIY_FIELD] = 2_345_678.9
    reply = await check(REPORT.replace("871,9", "2 345 678,9"))
    assert reply.startswith("✅") and "ℹ️" not in reply
    assert (saved(check, BANK), saved(check, CASH)) == (2_345_678.9, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("bank,cash,stated", [
    (2_350_000, 0, "2 350 000"),  # could really have been withdrawn in notes
    (2_340_000.1, 0, "2 345 678,9"),  # amount differs from the bank ledger
    (2_345_678.9, 90_000, "2 345 678,9"),  # Airtable has cash that the report calls bank
])
async def test_uncertain_cash_line_is_reported_not_moved(check, bank, cash, stated):
    check.rows[2]["fields"][JORIY_FIELD] = bank
    check.rows[3]["fields"][JORIY_FIELD] = cash
    reply = await check(MISPLACED.replace("2 345 678,9", stated))
    assert "✅" not in reply and "ℹ️" not in reply and "Naqd UZS" in reply
    assert saved(check, BANK) == 0 and saved(check, CASH) > 2_000_000


@pytest.mark.asyncio
async def test_moved_line_does_not_hide_another_difference(check):
    check.rows[2]["fields"][JORIY_FIELD] = 2_345_678.9
    check.rows[0]["fields"][JORIY_FIELD] = 5_000
    reply = await check(MISPLACED)
    assert "✅" not in reply and "P2P NBU" in reply and "⚠️ Bank" not in reply and "ℹ️" in reply
    check.notify.assert_awaited_once()


@pytest.mark.asyncio
async def test_misplaced_bank_money_is_moved_after_a_late_rollup(check):
    from copy import deepcopy

    stale = deepcopy(check.rows)
    stale[2]["fields"][JORIY_FIELD] = 9_000_000
    check.rows[2]["fields"][JORIY_FIELD] = 2_345_678.9
    check.read.side_effect = [(stale, True), (check.rows, True), (check.rows, True)]
    reply = await check(MISPLACED, wait_receipts=AsyncMock(return_value={check.tx[0]["id"]}))
    assert reply.startswith("✅") and "ℹ️" in reply
    assert (saved(check, BANK), saved(check, CASH)) == (2_345_678.9, 0)


@pytest.mark.asyncio
async def test_blocked_report_still_shows_the_misplaced_line(check):
    check.rows[2]["fields"][JORIY_FIELD] = 2_345_678.9
    check.rows[0]["fields"]["Balansga olinmagan xatolar soni"] = 1
    reply = await check(MISPLACED)
    assert "⚠️ Bank" in reply and "⚠️ Naqd UZS" in reply and "yozilmadi" in reply and "ℹ️" not in reply
    check.write.assert_not_awaited()
