"""Mustaqil tekshiruvchilar yozgan javoblar (oʻylab topilgan): yaxshisi mijozga boradi, asossiz vaʼda va narx toʻxtaydi.

Qator: [direct | comment, good | bad, mijozning gapi, modelning javobi]. Izohda narx yozilmaydi, faqat vaʼda tekshiriladi."""
import json
from pathlib import Path

import pytest

from src.services.core.instagram import astra_sales
from src.services.core.instagram.promise_filter import unsafe
from tests.test_instagram_sales_sentences import reply

ROWS = json.loads((Path(__file__).parent / "fixtures" / "instagram_answers.json").read_text(encoding="utf-8"))


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["direct", "comment"])
@pytest.mark.parametrize("kind", ["good", "bad"])
async def test_every_answer_ends_where_it_should(monkeypatch, where, kind):
    wrong, rows = [], [row for row in ROWS if row[:2] == [where, kind]]
    for _, _, asked, answer in rows:
        sent = await reply(monkeypatch, asked, answer) if where == "direct" else ""
        stopped = isinstance(sent, astra_sales.Unusable) if where == "direct" else unsafe(answer)
        if stopped != (kind == "bad"):
            wrong.append((asked, answer))
    assert rows and wrong == []
