"""Compare ledger balances and reported totals without trusting self-reported control lines."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from src.services.core.finance.balance_reconcile import (
    FAKT_DATE_FIELD,
    JORIY_FIELD,
    _select_name,
)

ACCOUNTS = {
    "P2P NBU": ("recNtlN2Sj7LDtkMG", "UZS", "P2P karta NBU"),
    "P2P TBC": ("recq0KsnYhoiDqLIR", "UZS", "P2P karta TBC"),
    "Bank": ("recHVOcCQkisfitiD", "UZS", "Bank UZS"),
    "Naqd UZS": ("recTZ8GgVFBdZGf8s", "UZS", "Naqd UZS"),
    "Naqd USD": ("recseGjV7hF4L1vl7", "USD", "Naqd USD"),
    "Korporativ karta": ("rec2nqxFmK0Iu0eB8", "UZS", "Korporativ karta"),
}
# Hisobotda boʻlmasligi mumkin: karta boʻsh boʻlsa jim, pul boʻlsa balance_errors aytadi.
OPTIONAL = {"Korporativ karta"}
BY_ID = {rid: key for key, (rid, _, _) in ACCOUNTS.items()}
CONTROL = "Balans nazorati (11.10.2026 dan)"
SOURCE = "Manba harakati (11.10+, valyutada)"
DEST = "Qabul harakati (11.10+, valyutada)"
RECIPIENT = "Transfer — qabul qiluvchi hisob"
TRANSACTION_FIELDS = ("Sana", "Turi", "Hisob", "Kirim UZS", "Chiqim UZS", CONTROL, SOURCE, DEST, RECIPIENT)
CENT = Decimal("0.01")
TOLERANCE_UZS = Decimal(1000)  # egasi qarori, 2026-12-26: shu summagacha farq xato emas
SMALLEST_COIN = Decimal(50)  # soʻmda bundan mayda naqd pul yoʻq
_SEPARATOR = re.compile(r"[:—–-]")
_LABELS = {k.lower(): k for k in ACCOUNTS}
_LABELS.update({"nbu": "P2P NBU", "tbc": "P2P TBC", "korporativ": "Korporativ karta"})


@dataclass
class DailyReport:
    report_date: date | None
    balances: dict[str, float] = field(default_factory=dict)
    invalid: bool = False
    flow_lines: list[str] = field(default_factory=list)


def money(value: object) -> Decimal | None:
    if not isinstance(value, (float, int, Decimal)) or isinstance(value, bool):
        return None
    try:
        amount = Decimal(str(value))
        return amount.quantize(CENT, rounding=ROUND_HALF_UP) if amount.is_finite() else None
    except InvalidOperation:
        return None


def _matches_recorded_money(actual: Decimal, reported: Decimal, currency: str = "UZS") -> bool:
    """Small soʻm differences (tiyin, bank fees) are accepted; dollars must match to the cent."""
    if currency != "UZS":
        return actual == reported
    return abs(actual - reported) <= TOLERANCE_UZS


def fmt(amount: Decimal, currency: str = "UZS") -> str:
    places = 0 if amount == int(amount) else 2
    number = f"{amount:,.{places}f}".replace(",", " ").replace(".", ",")
    return number + (" $" if currency == "USD" else " soʻm")


def split_amount(line: str) -> tuple[str, str]:
    """Split once so the second dash in a negative value is preserved."""
    parts = _SEPARATOR.split(line, maxsplit=1)
    if len(parts) != 2:
        return "", ""
    return parts[0].strip().lower(), parts[1].strip()


def parse_amount(raw: str, currency: str | None = None) -> float | None:
    s = re.sub(r"\s+", "", raw or "").lower()
    unit = re.search(r"(\$|usd|uzs|so[ʻ‘’ʼ']?m|сум)$", s)
    if unit:
        if currency and (unit[0] in {"usd", "$"}) != (currency == "USD"):
            return None
        s = s[:unit.start()]
    if re.fullmatch(r"-?\d{1,3}(?:\.\d{3}){2,}", s):
        s = s.replace(".", "")
    if not re.fullmatch(r"-?\d{1,13}(?:[.,]\d{1,2})?", s):
        return None
    return float(s.replace(",", "."))


def is_complete(report: DailyReport) -> bool:
    return not report.invalid and ACCOUNTS.keys() - OPTIONAL <= report.balances.keys() <= ACCOUNTS.keys()


def check_accounts(report: DailyReport, rows: list[dict]) -> list[str]:
    """Never write into an ambiguous, renamed, stale or incomplete account set."""
    errors = []
    if not is_complete(report):
        missing = ", ".join(sorted(ACCOUNTS.keys() - OPTIONAL - report.balances.keys()))
        errors.append("⚠️ «Kun oxiri pul» qatorlarini tekshiring. " + missing)
    ids = [r.get("id") for r in rows if r.get("fields", {}).get("Faol")]
    known = [r.get("id") for r in rows if r.get("id") in BY_ID]
    if len(known) != len(BY_ID) or len(ids) != len(BY_ID) or set(ids) != BY_ID.keys():
        errors.append("⚠️ Airtable’dagi faol hisoblar roʻyxati hisobotga toʻgʻri kelmadi.")
    for row in rows:
        key = BY_ID.get(row.get("id"))
        if not key:
            continue
        f = row["fields"]
        _, currency, name = ACCOUNTS[key]
        if (not f.get("Faol") or f.get("Hisob nomi") != name
                or _select_name(f.get("Valyuta")) != currency
                or f.get("Balansga olinmagan xatolar soni") != 0
                or money(f.get(JORIY_FIELD)) is None):
            errors.append(f"⚠️ {key} hisobini Airtable’da tekshirib boʻlmadi.")
        if f.get(FAKT_DATE_FIELD) and str(f[FAKT_DATE_FIELD]) > str(report.report_date):
            errors.append(f"⚠️ {key} uchun yangiroq saldo mavjud.")
    return errors


def balance_errors(report: DailyReport, rows: list[dict], later: dict[str, Decimal]) -> list[str]:
    by_id = {r["id"]: r["fields"] for r in rows}
    errors = []
    for key, (rid, currency, _) in ACCOUNTS.items():
        current = money(by_id.get(rid, {}).get(JORIY_FIELD))
        stated = money(report.balances.get(key))
        if current is None or (stated is None and key not in OPTIONAL):
            errors.append(f"❔ {key} qoldigʻi toʻliq emas.")
            continue
        closing = current - later.get(key, Decimal(0))
        if stated is None:
            if not _matches_recorded_money(closing, Decimal(0), currency):
                errors.append(f"❔ {key} hisobotda yoʻq, Airtableʼda {fmt(closing, currency)}. Qoldigʻini ham yozing.")
            continue
        if not _matches_recorded_money(closing, stated, currency):
            errors.append(
                f"⚠️ {key}: Airtable {fmt(closing, currency)}, hisobot {fmt(stated, currency)}, "
                f"farq {fmt(stated - closing, currency)}"
            )
    return errors


def bank_written_as_cash(report: DailyReport, rows: list[dict], later: dict[str, Decimal]) -> DailyReport | None:
    """Exchange Bank and Naqd UZS when the accountant put the bank money on the cash line.

    Airtable must agree with both exchanged lines and with neither line as written.
    A sum that can exist in cash may really have been withdrawn, so a person checks it.
    """
    by_id = {r["id"]: r["fields"] for r in rows}
    said, closing = {}, {}
    for key in ("Bank", "Naqd UZS"):
        said[key] = money(report.balances.get(key))
        current = money(by_id.get(ACCOUNTS[key][0], {}).get(JORIY_FIELD))
        if said[key] is None or current is None:
            return None
        closing[key] = current - later.get(key, Decimal(0))
    bank, cash = said["Bank"], said["Naqd UZS"]
    if cash <= 0 or cash % SMALLEST_COIN == 0:
        return None
    if _matches_recorded_money(closing["Bank"], bank) or _matches_recorded_money(closing["Naqd UZS"], cash):
        return None
    if not (_matches_recorded_money(closing["Bank"], cash) and _matches_recorded_money(closing["Naqd UZS"], bank)):
        return None
    balances = {**report.balances, "Bank": report.balances["Naqd UZS"], "Naqd UZS": report.balances["Bank"]}
    return replace(report, balances=balances)


@dataclass
class Ledger:
    later: dict[str, Decimal] = field(default_factory=lambda: defaultdict(Decimal))
    totals: dict[tuple[str, str], Decimal] = field(default_factory=lambda: defaultdict(Decimal))
    count: int = 0


def _account(links: list) -> str:
    if not isinstance(links, list) or len(links) != 1:
        raise ValueError("Missing or ambiguous account")
    link = links[0]
    return BY_ID[link["id"] if isinstance(link, dict) else link]


def _apply(ledger: Ledger, f: dict, later: bool) -> None:
    key = _account(f["Hisob"])
    kind = _select_name(f["Turi"])
    if f[CONTROL] != "OK" or kind not in ("Kirim", "Chiqim", "Transfer"):
        raise ValueError("Invalid ledger row")
    if kind == "Transfer":
        target = _account(f[RECIPIENT])
        debit, credit = _movement(f[SOURCE]), _movement(f[DEST])
        if key == target or debit >= 0 or credit <= 0:
            raise ValueError("Invalid transfer")
        if later:
            ledger.later[key] += debit
            ledger.later[target] += credit
        else:
            ledger.count += 1
        return
    if later:
        movement = _movement(f[SOURCE])
        if not movement or (movement > 0) != (kind == "Kirim"):
            raise ValueError("Invalid movement direction")
        ledger.later[key] += movement
        return
    ledger.count += 1
    amount = money(f[kind + " UZS"])
    if amount is None or amount <= 0:
        raise ValueError("Invalid transaction amount")
    ledger.totals[kind, key] += amount
    ledger.totals[kind, ""] += amount


def _movement(value: object) -> Decimal:
    amount = money(value)
    if amount is None:
        raise ValueError("Missing account movement")
    return amount


def ledger_at(rows: list[dict], day: date) -> Ledger:
    ledger = Ledger()
    seen = set()
    for row in rows:
        f = row["fields"]
        when = date.fromisoformat(f["Sana"])
        if when < day:
            continue
        if not row["id"] or row["id"] in seen:
            raise ValueError("Invalid transaction ID")
        seen.add(row["id"])
        _apply(ledger, f, when > day)
    return ledger


def _reported(lines: list[str]) -> dict[tuple[str, str], Decimal]:
    values = {}
    for line in lines:
        label, raw = split_amount(line)
        if label == "sof cashflow":
            kind, key = "Sof cashflow", ""
        else:
            prefix, _, name = label.partition(" ")
            if prefix not in ("kirim", "chiqim"):
                raise ValueError("Invalid flow line")
            kind, key = prefix.capitalize(), _LABELS[name] if name else ""
        amount = money(parse_amount(raw, "UZS"))
        if amount is None or (kind, key) in values or key == "Naqd USD":
            raise ValueError("Invalid or ambiguous amount")
        values[kind, key] = amount
    return values


def flow_errors(report: DailyReport, ledger: Ledger) -> list[str]:
    try:
        values = _reported(report.flow_lines)
        net = values.pop(("Sof cashflow", ""))
    except (ValueError, KeyError):
        return ["⚠️ Kirim, chiqim yoki sof oqim formati tekshirilmadi."]
    if not ledger.count:
        return [(
            "⚠️ Shu sana uchun Airtable’da tranzaksiya topilmadi. "
            f"Kirim, chiqim va hisobotdagi {fmt(net)} sof oqim tasdiqlanmadi."
        )]
    errors = []
    for kind in ("Kirim", "Chiqim"):
        parts = {k: v for (label, k), v in values.items() if label == kind}
        if not parts or ("" in parts and len(parts) > 1):
            errors.append(f"⚠️ {kind} jami noaniq.")
            continue
        parts[""] = sum(parts.values())
        for key, amount in parts.items():
            actual = ledger.totals[kind, key]
            if not _matches_recorded_money(actual, amount):
                label = (kind + " " + key).strip()
                errors.append(f"⚠️ {label}: Airtable {fmt(actual)}, hisobot {fmt(amount)}")
    actual_net = ledger.totals["Kirim", ""] - ledger.totals["Chiqim", ""]
    if not _matches_recorded_money(actual_net, net):
        errors.append(f"⚠️ Sof oqim: Airtable {fmt(actual_net)}, hisobot {fmt(net)}")
    return errors


def success(ledger: Ledger, accounts: int) -> str:
    income, cost = ledger.totals["Kirim", ""], ledger.totals["Chiqim", ""]
    return (
        f"✅ Airtable bilan {accounts}/{accounts} qoldiq va kunlik jami summalar mos ({ledger.count} ta yozuv; 1 000 soʻmgacha farq xato hisoblanmadi)."
        f"\nKirim {fmt(income)}, chiqim {fmt(cost)}, sof oqim {fmt(income - cost)}."
        "\nBank koʻchirmasi va alohida toʻlovlar tekshirilmadi."
    )
