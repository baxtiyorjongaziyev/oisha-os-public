"""Receive an authorized daily report, verify against Airtable and save its reported balances."""

from __future__ import annotations

import asyncio
import logging
import os
import re
from collections.abc import Awaitable, Callable
from datetime import date

from src.services.core.finance.balance_reconcile import FAKT_DATE_FIELD, FAKT_FIELD
from src.services.core.finance.daily_report_check import (
    ACCOUNTS,
    TRANSACTION_FIELDS,
    DailyReport,
    Ledger,
    balance_errors,
    bank_written_as_cash,
    check_accounts,
    flow_errors,
    fmt,
    is_complete,
    ledger_at,
    money,
    parse_amount,
    split_amount,
    success,
)

logger = logging.getLogger(__name__)

SOURCE_LABEL = "Moliya guruhi — kunlik hisobot"
SOURCE_FIELD = "Fakt saldo manbasi"
SECTION_MARK = "kun oxiri pul"
MAX_DATE_SKEW_DAYS = 2
ACCOUNT_MAP = {key: (rid, currency) for key, (rid, currency, _) in ACCOUNTS.items()}
# Recognize legacy statements, but a single P2P line cannot stand in for both cards.
ACCOUNT_MAP["P2P"] = ACCOUNT_MAP["P2P NBU"]
_HEADER_RE = re.compile(
    r"^[^\w\r\n]{0,16}kunlik[ \t]+moliya[ \t—–:\-]{0,16}(\d{1,2})\.(\d{1,2})\.(\d{4})\b",
    re.IGNORECASE,
)
Reader = Callable[[], Awaitable[tuple[list[dict], bool]]]
Writer = Callable[[str, dict], Awaitable[bool]]
_ingest_lock = asyncio.Lock()
_waiting_reports: dict[date, DailyReport] = {}


def is_daily_report(text: str) -> bool:
    return bool(_HEADER_RE.match((text or "").strip()))


def _parse_balance_line(line: str) -> tuple[str, float] | None:
    label, raw = split_amount(line)
    if "korporativ" in label.split():  # "Korporativ", "TBC korporativ karta"
        label = "korporativ karta"
    key = next((k for k in ACCOUNT_MAP if k.lower() == label), None)
    if not key:
        return None
    amount = parse_amount(raw, ACCOUNT_MAP[key][1])
    return (key, amount) if amount is not None else None


def parse_daily_report(text: str) -> DailyReport:
    report = DailyReport(None)
    header = _HEADER_RE.match((text or "").strip())
    if header:
        try:
            day, month, year = map(int, header.groups())
            report.report_date = date(year, month, day)
        except ValueError:
            return report
    in_section = False
    for raw in (text or "").strip().splitlines()[1:]:
        line = " ".join(raw.split())
        if not line:
            continue
        low = line.lower()
        if low.startswith("nazorat"):
            break
        if not in_section:
            if low.rstrip(" :") == SECTION_MARK:
                in_section = True
            elif low.startswith(("kirim", "chiqim", "sof cashflow")):
                report.flow_lines.append(line)
            continue
        parsed = _parse_balance_line(line)
        if parsed is None or parsed[0] in report.balances:
            report.invalid = True
        else:
            report.balances[parsed[0]] = parsed[1]
    return report


def is_authorized_sender(user_id: int) -> bool:
    from src.settings import settings

    allowed = set()
    for raw in (os.getenv("MOLIYACHI_TELEGRAM_ID", ""), getattr(settings, "OWNER_ID", None)):
        try:
            uid = int(raw or 0)
        except (TypeError, ValueError):
            continue
        if uid > 0:
            allowed.add(uid)
    return user_id > 0 and user_id in allowed


def build_reconcile_reply(
    report: DailyReport, records: list[dict], ledger: Ledger | None = None,
) -> tuple[str, bool]:
    errors = check_accounts(report, records)
    if ledger is None:
        errors.append("⚠️ Airtable tranzaksiyalarini tekshirib boʻlmadi.")
        return "\n".join(errors), True
    errors.extend(balance_errors(report, records, ledger.later))
    errors.extend(flow_errors(report, ledger))
    if errors:
        return "\n".join(errors), True
    return success(ledger, len(report.balances)), False


async def _write_airtable(record_id: str, fields: dict) -> bool:
    from src.services.core.airtable_sync import AirtableSync

    def _patch() -> bool:
        return bool(AirtableSync(table_name="Hisoblar").update_project_fields(record_id, fields))

    return await asyncio.to_thread(_patch)


async def _read_hisoblar() -> tuple[list[dict], bool]:
    from src.schedulers.moliya.helpers import read_table_checked

    return await read_table_checked("Hisoblar")


async def _read_transactions() -> tuple[list[dict], bool]:
    from src.schedulers.moliya.helpers import read_table_checked

    return await read_table_checked("Tranzaksiyalar", fields=TRANSACTION_FIELDS)


async def _save(report: DailyReport, write: Writer, read_records: Reader) -> tuple[list[str], list[dict]]:
    expected = {}
    failed = []
    for key, amount in report.balances.items():
        rid, _ = ACCOUNT_MAP[key]
        fields = {
            FAKT_FIELD: amount,
            FAKT_DATE_FIELD: report.report_date.isoformat(),
            SOURCE_FIELD: SOURCE_LABEL,
        }
        expected[rid] = fields
        if not await write(rid, fields):
            failed.append(key)
    rows, ok = await read_records()
    actual = {r["id"]: r["fields"] for r in rows} if ok else {}
    for key in report.balances:
        rid, _ = ACCOUNT_MAP[key]
        saved, wanted = actual.get(rid, {}), expected[rid]
        if key not in failed and (money(saved.get(FAKT_FIELD)) != money(wanted[FAKT_FIELD])
                or saved.get(FAKT_DATE_FIELD) != wanted[FAKT_DATE_FIELD]
                or saved.get(SOURCE_FIELD) != SOURCE_LABEL):
            failed.append(key)
    return failed, rows


async def _process(report: DailyReport, read_records: Reader, read_transactions: Reader, write: Writer,
                   *, expected_ids: set[str]):
    rows, ok = await read_transactions()
    if expected_ids:
        for delay in (1, 2, 4):
            if not ok or expected_ids.issubset(row.get("id") for row in rows):
                break
            await asyncio.sleep(delay)
            rows, ok = await read_transactions()
        if not ok or not expected_ids.issubset(row.get("id") for row in rows):
            return "⚠️ Chek yozuvi Airtableʼda hali tasdiqlanmadi. Hisobot tekshirilmadi. Saldo yozilmadi.", True
    records, ok_accounts = await read_records()
    if not ok_accounts:
        return "⚠️ Airtable hisoblari oʻqilmadi. Saldo yozilmadi.", True
    ledger = None
    if ok:
        try:
            ledger = ledger_at(rows, report.report_date)
        except (KeyError, TypeError, ValueError, ArithmeticError):
            logger.warning("[DAILY-REPORT] Invalid transaction data for %s", report.report_date)
    moved = None
    if ledger is not None and not check_accounts(report, records):
        moved = bank_written_as_cash(report, records, ledger.later)
    if moved:
        report = moved
    reply, alert = build_reconcile_reply(report, records, ledger)
    if ledger is None or check_accounts(report, records):
        return reply + "\nFakt saldo yozilmadi.", True
    # Fakt saldo is the reporter's observation, including discrepancies, never the comparison source.
    # The only correction is the line: bank money written as cash goes to Bank with the reported amount.
    failed, refreshed = await _save(report, write, read_records)
    if expected_ids and not failed and not moved:  # the balance rollup may have caught up only now
        moved = bank_written_as_cash(report, refreshed, ledger.later)
        if moved:
            report = moved
            failed, refreshed = await _save(report, write, read_records)
    if failed:
        warning = "❗ Fakt saldo saqlangani tasdiqlanmadi: " + ", ".join(failed)
        return (reply + "\n" if alert else "") + warning, True
    if not alert or expected_ids:
        # A newly visible receipt can precede the corresponding balance rollup.
        reply, alert = build_reconcile_reply(report, refreshed, ledger)
    if moved:
        reply += (
            f"\nℹ️ Bank puli «Naqd UZS» qatorida ekan, «Bank»ka yozdim: {fmt(money(report.balances['Bank']))}. "
            "Keyingi hisobotda uni «Bank» qatoriga yozing."
        )
    return reply, alert


async def ingest_daily_report(
    text: str,
    *,
    sender_id: int,
    message_date: date,
    write: Writer = _write_airtable,
    read_records: Reader = _read_hisoblar,
    read_transactions: Reader = _read_transactions,
    wait_receipts: Callable[[date], Awaitable[set[str] | None]] | None = None,
    notify_owner: Callable[[str], Awaitable[bool]] | None = None,
) -> str | None:
    if not is_daily_report(text) or not is_authorized_sender(sender_id):
        return None
    report = parse_daily_report(text)
    rdate = report.report_date
    if not rdate or not 0 <= (message_date - rdate).days <= MAX_DATE_SKEW_DAYS:
        return "⚠️ Sanani tekshiring. Airtable’ga yozilmadi."
    if not is_complete(report):
        return (
            "⚠️ «Kun oxiri pul» boʻlimi toʻliq yoki aniq emas. Har bir hisobni bir martadan "
            "kiriting: P2P NBU, P2P TBC, Naqd UZS, Naqd USD, Bank. "
            "Korporativ kartada pul boʻlsa, uni ham yozing. Saldo yozilmadi."
        )
    # A corrected report can arrive while its original is waiting for a receipt.
    # Keep only the latest valid version and never block a different day's wait.
    _waiting_reports[rdate] = report
    try:
        expected = await wait_receipts(rdate) if wait_receipts else set()
        async with _ingest_lock:
            if _waiting_reports.get(rdate) is not report:
                return None
            if expected is None:
                reply, alert = (
                    "⚠️ Chek Airtableʼga yozilgani tasdiqlanmadi. Hisobot tekshirilmadi. "
                    "Chek holatini tekshirib, hisobotni qayta yuboring.",
                    True,
                )
            else:
                reply, alert = await _process(report, read_records, read_transactions, write, expected_ids=expected)
    except Exception:
        logger.exception("[DAILY-REPORT] Failed to verify report for %s", rdate)
        reply, alert = "⚠️ Airtable tekshiruvi tugamadi. Saldo saqlangani tasdiqlanmadi.", True
    finally:
        if _waiting_reports.get(rdate) is report:
            del _waiting_reports[rdate]
    logger.info("[DAILY-REPORT] date=%s accounts=%d alert=%s", rdate, len(report.balances), alert)
    if alert and notify_owner is not None:
        await notify_owner(f"📊 Kunlik moliya {rdate:%d.%m.%Y}\n{reply}")
    return reply
