"""Eski cheklarni tekshirish skripti: maʼlumotlar oʻylab topilgan."""
from datetime import date

import pytest

from scripts.prod import receipt_read_check as check
from src.services.core.finance.payment_card import ACCOUNTS

TODAY = date(2026, 12, 23)
RECEIPT = {"is_receipt": True, "status": "success", "amount": 100000, "commission": 1000, "total": 101000,
           "currency": "UZS", "date": "2026-12-20", "bank": "TBC", "purpose": "Sinov"}
TBC = ACCOUNTS["tbc"][1]


def test_all_fields_match():
    result = check.compare(RECEIPT, "Chiqim", 101000.0, "2026-12-20", TBC, TODAY)
    assert result["summa"] and result["sana"] and result["hisob"] and not result["komissiyasiz summa"]


def test_amount_without_fee_and_next_day():
    result = check.compare(RECEIPT, "Chiqim", 100000.0, "2026-12-21", ACCOUNTS["nbu"][1], TODAY)
    assert result == {"chek deb tanildi": True, "chek soʻmda": True, "summa oʻqildi": True, "sana oʻqildi": True,
                      "hisob oʻqildi": True, "summa": False, "komissiyasiz summa": True, "sana": False,
                      "sana bir kun farq bilan": True, "hisob": False}


def test_income_account_is_not_compared():
    assert "hisob" not in check.compare(RECEIPT, "Kirim", 100000.0, "2026-12-20", TBC, TODAY)


@pytest.mark.parametrize("receipt", [None, {"is_receipt": False}])
def test_unread_receipt(receipt):
    assert check.compare(receipt, "Chiqim", 1.0, "2026-12-20", TBC, TODAY) == {"chek deb tanildi": False}


def test_only_route_keys_are_taken():
    text = 'BOT_TOKEN=sir OISHA_SUBSCRIPTION_ONLY=1 "NAME=ikki soʻz" OISHA_ASTRA_BACKGROUND=1'
    assert check.service_env(text) == {"OISHA_SUBSCRIPTION_ONLY": "1", "OISHA_ASTRA_BACKGROUND": "1"}


def test_newest_single_file_rows_first():
    rows = [{"id": f"r{n}", "fields": {"d": f"2026-12-{n:02d}", "f": [1] * (2 if n == 20 else 1)}} for n in range(1, 21)]
    picked = check.pick(rows, "d", "f")
    assert [row["id"] for row in picked] == [f"r{n}" for n in range(19, 5, -1)]


def test_log_has_no_amounts_or_names(monkeypatch, capsys):
    monkeypatch.setattr(check, "load_service_env", lambda: None)
    seen = []

    async def run(names):
        seen.extend(names)
        raise RuntimeError("Sinov 101000")

    monkeypatch.setattr(check, "run", run)
    monkeypatch.setattr("sys.argv", ["check", "--env", "/dev/null"])
    assert check.main() == 1
    assert seen == ["chatgpt", "claude", "gemini"]
    assert capsys.readouterr().out == "tekshiruv oxiriga yetdi: mos emas\n"
