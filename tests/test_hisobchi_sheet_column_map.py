"""Rows read back from Hisobchi sheets must be understood after a restart."""

import re

import gspread
import pytest

from src.services.core.finance.gsheets.constants import (
    SHEET_HEADERS,
    SHEET_PUL_OQIMI,
    SHEET_QOIDALAR,
    SHEET_SHAXSIY,
    SHEET_XOTIRA,
)
from src.services.core.finance.gsheets.store import HisobchiGsheetStore

SHEETS = (SHEET_PUL_OQIMI, SHEET_SHAXSIY, SHEET_QOIDALAR, SHEET_XOTIRA)


class _Client(gspread.HTTPClient):
    """In-memory Google Sheets values API; numbers typed as text become numbers."""

    def __init__(self):
        self.sheets = {name: [list(SHEET_HEADERS[name])] for name in SHEETS}

    @staticmethod
    def _cell(value):
        return int(value) if re.fullmatch(r"\d{1,15}", str(value)) else value

    def _sheet(self, range_name):
        return self.sheets[range_name.split("!")[0].strip("'")]

    def values_get(self, _id, range_name, params=None):
        return {"range": range_name, "majorDimension": "ROWS", "values": [list(r) for r in self._sheet(range_name)]}

    def values_append(self, _id, range_name, params, body):
        self._sheet(range_name).extend([self._cell(c) for c in r] for r in body["values"])
        return {}

    def values_update(self, _id, range_name, params=None, body=None):
        assert params["valueInputOption"] == "USER_ENTERED"
        row = self._sheet(range_name)[int(re.search(r"!A(\d+)", range_name)[1]) - 1]
        for i, value in enumerate(body["values"][0]):
            if value is not None:  # the API leaves null cells untouched
                row[i] = self._cell(value)
        return {}


@pytest.fixture
def client():
    return _Client()


def _start(client, monkeypatch):
    """A fresh process: only what is in the sheets survives."""
    monkeypatch.setattr(HisobchiGsheetStore, "_authenticate", lambda self: None)
    store = HisobchiGsheetStore("sheet-id")
    store.spreadsheet = object.__new__(gspread.Spreadsheet)
    store._worksheets = {
        name: gspread.Worksheet(
            store.spreadsheet, {"title": name, "sheetId": i, "index": i}, "sheet-id", client
        )
        for i, name in enumerate(SHEETS)
    }
    store._load_cache()
    return store


def _tx(message_id, ownership="business"):
    return dict(
        source_bot="uzcard", direction="out", amount=50000, merchant="TEST SHOP",
        card_suffix="0123", tx_time="10:00", balance=None, raw_text="x",
        ownership=ownership, source_message_id=message_id,
    )


def _column(client, sheet, header):
    i = SHEET_HEADERS[sheet].index(header)
    return [row[i] for row in client.sheets[sheet][1:]]


async def test_saved_transaction_is_recognised_after_restart(client, monkeypatch):
    tx_id, created = await _start(client, monkeypatch).save_transaction_once(**_tx(1))
    assert created

    store = _start(client, monkeypatch)

    assert await store.save_transaction_once(**_tx(1)) == (0, False)
    tx = await store.get_transaction(tx_id)
    assert (tx["merchant"], tx["amount"], tx["card_suffix"]) == ("TEST SHOP", 50000, "0123")
    assert tx["status"] == await store.get_transaction_status(tx_id) == "pending"


async def test_learned_rule_and_category_survive_restart(client, monkeypatch):
    store = _start(client, monkeypatch)
    key = dict(merchant="TEST SHOP", card_suffix="0123", direction="out", amount=50000)
    await store.learn_rule(**key, category="Ofis", ownership="business")
    await store.learn_category("TEST SHOP", "Ofis")

    store = _start(client, monkeypatch)

    assert await store.get_known_rule(**key) == {"category": "Ofis", "ownership": "business"}
    assert await store.get_known_category("TEST SHOP") == "Ofis"
    # Updating one value must not blank the other cells of the row.
    await store.learn_category("TEST SHOP", "Reklama")
    assert _column(client, SHEET_XOTIRA, "Kategoriya") == ["Reklama"]
    assert _column(client, SHEET_XOTIRA, "#") == [1]


async def test_categorize_updates_only_its_own_row(client, monkeypatch):
    store = _start(client, monkeypatch)
    business, _ = await store.save_transaction_once(**_tx(1))
    personal, _ = await store.save_transaction_once(**_tx(2, "personal"))
    assert business != personal

    store = _start(client, monkeypatch)
    await store.categorize(personal, "Oziq-ovqat")

    assert _column(client, SHEET_SHAXSIY, "Kategoriya") == ["Oziq-ovqat"]
    assert _column(client, SHEET_PUL_OQIMI, "Kategoriya") == [""]
    assert await store.get_transaction_status(personal) == "categorized"


async def test_reply_matches_only_the_message_it_answers(client, monkeypatch):
    store = _start(client, monkeypatch)
    first, _ = await store.save_transaction_once(**_tx(1))
    second, _ = await store.save_transaction_once(**_tx(2))
    await store.update_finance_msg(first, 101, -5)
    await store.update_finance_msg(second, 102, -5)

    assert (await store.get_pending_by_finance_msg(-5, 102))["id"] == second
    assert await store.get_pending_by_finance_msg(-5, 999) is None
