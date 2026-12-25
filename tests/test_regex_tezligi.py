"""Mijoz matni bilan ishlaydigan regexlar uzun takror matnda ham tez ishlashi va maʼnosi oʻzgarmasligi."""
import time

import pytest

from src.services.core.business_reply.automatic import SPECIAL
from src.services.core.instagram.dm_prices import _BETWEEN, _CLAUSE, _without_question
from src.services.core.instagram.promise_filter import NEGATIVE
from src.services.core.instagram.uslub import matches


@pytest.mark.parametrize("run", [
    lambda: SPECIAL.search("pul" * 20_000),
    lambda: _BETWEEN.fullmatch("," + "va0" * 20_000),
    lambda: _CLAUSE.sub(_without_question, " " * 60_000),
    lambda: NEGATIVE.search("0" * 60_000),
    lambda: matches('"' * 60_000),
])
def test_uzun_takror_matn_tez(run):
    start = time.perf_counter()
    run()
    assert time.perf_counter() - start < 2


def test_manosi_saqlangan():
    assert matches("«Uslub»!") and matches("УСЛУБ 🔥")
    assert not matches("uslub kerak") and not matches("@uslub") and not matches("")
    assert SPECIAL.search("pulimni qaytaring") and not SPECIAL.search("pul kerak")
    assert _CLAUSE.sub(_without_question, "Salom. Logongiz bormi?? Ha") == "Salom.   Ha"
    assert _CLAUSE.sub(_without_question, "Logo 5 mln soʻmmi?") == "Logo 5 mln soʻmmi?"
    assert _BETWEEN.fullmatch(", logo va ") is None and _BETWEEN.fullmatch(" va yangi ")
    assert NEGATIVE.search("bu arzonmas") and NEGATIVE.search("arzonmasligi") and not NEGATIVE.search("kamaytiramiz")
