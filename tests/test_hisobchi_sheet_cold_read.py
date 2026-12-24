"""Hisobchi sheet reads must not wait for a whole-workbook recalculation."""

import gspread
import requests

from src.services.core.finance.gsheets.client import GsheetClientMixin
from src.services.core.finance.gsheets.constants import (
    SHEET_HEADERS,
    SHEET_KEYS,
    SHEET_PUL_OQIMI,
)


def _store(rows, *, cold):
    """Store whose HTTP layer behaves like Google: computed values stall when cold."""
    calls = []

    def values_get(_spreadsheet_id, _range, params=None):
        calls.append(params)
        if cold and params["valueRenderOption"] != "FORMULA":
            raise requests.exceptions.ReadTimeout("workbook is recalculating")
        return {"range": "A1", "majorDimension": "ROWS", "values": rows}

    client = object.__new__(gspread.HTTPClient)
    client.values_get = values_get
    ws = gspread.Worksheet(
        object.__new__(gspread.Spreadsheet),
        {"title": SHEET_PUL_OQIMI, "sheetId": 1, "index": 0},
        "sheet-id",
        client,
    )
    store = object.__new__(GsheetClientMixin)
    store._worksheets = {SHEET_PUL_OQIMI: ws}
    store._next_ids = {}
    return store, calls


def _rows(amount):
    values = {"id": 1, "date": "2026-12-01 10:00:00", "amount": amount, "fingerprint": "fp-1"}
    return [
        list(SHEET_HEADERS[SHEET_PUL_OQIMI]),
        [values.get(key, "") for key in SHEET_KEYS[SHEET_PUL_OQIMI]],
    ]


def test_cache_loads_while_workbook_is_recalculating():
    store, calls = _store(_rows(50000), cold=True)

    store._load_sheet_cache(SHEET_PUL_OQIMI)

    # A failed read looks like an empty sheet, so the next row would reuse id 1.
    assert store._next_ids[SHEET_PUL_OQIMI] == 2
    # Dates must stay text, not spreadsheet serial numbers.
    assert calls[0]["dateTimeRenderOption"] == "FORMATTED_STRING"


def test_sheet_with_formula_cell_is_read_as_computed_values():
    store, calls = _store(_rows("=D3*2"), cold=False)

    store._load_sheet_cache(SHEET_PUL_OQIMI)

    assert len(calls) == 2
    assert calls[1]["valueRenderOption"] != "FORMULA"
