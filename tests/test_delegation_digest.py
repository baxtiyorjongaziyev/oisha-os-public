"""Eslatma xabari koʻrinishi. Faqat soxta vazifalar, Telegram yoki CRM chaqirilmaydi."""
from datetime import datetime

import pytest

from src.handlers import delegation as h
from src.services.core import delegation as d
from src.services.core import delegation_digest as dg

NOW = datetime(2030, 1, 7, 15)


def row(**kw):
    base = dict(id=2, boss=1, worker=2, name="Tetamura", due="2030-01-07 14:00",
                state="yangi", goal="maket", criteria="PDF")
    return base | kw


def test_links_become_words_and_codes_disappear():
    goal = ("Aziz Karimov https://jonbranding.amocrm.ru/leads/detail/59900001 #59900001 "
            "ga logo taklifini yuborish")
    body = dg.digest(2, [(row(goal=goal), "")], NOW)
    assert '<a href="https://jonbranding.amocrm.ru/leads/detail/59900001">Aziz Karimov</a>' in body
    assert "#59900001" not in body and body.count("59900001") == 1
    assert "Mezon" not in body and "Yordam /vazifa" not in body and "→" not in body
    assert "berildi" not in body and "Toshkent —" not in body
    assert "Muddat: bugun 14:00, vaqti oʻtdi" in body


def test_telegram_link_in_brackets():
    text, link, label = dg.clean_goal("Mijoz: Dilnoza (t.me/dilnoza_uz) bilan uchrashuv")
    assert link == "https://t.me/dilnoza_uz" and label == "Dilnoza"
    assert text.replace(dg.MARK, label) == "Mijoz: Dilnoza bilan uchrashuv"


def test_bare_lead_number_and_unknown_name():
    body = dg.digest(2, [(row(goal="https://jonbranding.amocrm.ru/leads/detail/777777 ni yopish"), "")], NOW)
    assert ">Mijoz kartasi</a> — ni yopish" in body
    assert "777777</a>" not in body


def test_html_is_escaped():
    body = dg.digest(2, [(row(goal="<b>x</b> & y"), "")], NOW)
    assert "&lt;b&gt;x&lt;/b&gt; &amp; y" in body


@pytest.mark.parametrize("goal", ["SINOV-7 Test", "sinov 3", "TEST vazifa"])
def test_training_jobs_are_detected(goal):
    assert dg.is_test(row(goal=goal))


def test_real_words_are_not_tests():
    assert not dg.is_test(row(goal="Sinovdan oʻtgan mijozga qoʻngʻiroq"))


def test_due_words():
    assert dg.human_due("2030-01-08 10:30", NOW) == "ertaga 10:30"
    assert dg.human_due("2030-01-06 17:08", NOW) == "kecha 17:08, vaqti oʻtdi"
    assert dg.human_due("2030-02-03 09:00", NOW) == "3-fevral 09:00"


def test_boss_sees_question_and_worker_name():
    body = dg.digest(1, [(row(state="savol"), "ertaga qilsam boʻladimi?")], NOW)
    assert "(Tetamura)" in body and "«ertaga qilsam boʻladimi?»" in body
    assert "<code>/v 2 izoh javob</code>" in body


def test_long_list_is_cut():
    entries = [(row(id=i, due=f"2030-01-07 {i % 10:02d}:00"), "") for i in range(1, 14)]
    body = dg.digest(2, entries, NOW)
    assert body.startswith("Bugun eslatadigan 13 ta ish bor:")
    assert "Yana 3 ta ish bor" in body and len(body) < 4096


@pytest.fixture
def jobs(tmp_path, monkeypatch):
    monkeypatch.setattr(d, "DB", tmp_path / "jobs.db")
    monkeypatch.setattr(d, "now", lambda: datetime(2030, 1, 7, 10))
    monkeypatch.setattr(h, "roster", lambda: {2: {"name": "Test", "key": "2"}})
    for n, goal in enumerate(["maket", "logo", "SINOV-7 Test"]):
        h.command(1, f"r{n}", "vazifa", f"2 | 2030-01-07 14:00 | {goal} | PDF", lambda x: x == 1)
    monkeypatch.setattr(d, "now", lambda: datetime(2030, 1, 7, 15))


def test_one_message_per_person_and_no_training(jobs):
    sent = h.alerts()
    assert sorted(batch.uid for batch in sent) == [1, 2]
    worker = next(batch.text() for batch in sent if batch.uid == 2)
    assert "2 ta ish" in worker and "SINOV" not in worker
    assert not h.alerts()


@pytest.mark.asyncio
async def test_html_rejection_falls_back_to_plain_text():
    from unittest.mock import AsyncMock

    from aiogram.exceptions import TelegramBadRequest

    bot = AsyncMock()
    bot.send_message.side_effect = [TelegramBadRequest(method=None, message="bad html"), None]
    ok = await h.notify(bot, 1, '<a href="https://t.me/x">Ali</a> &amp; Vali', lambda u: True,
                        options=h.DIGEST_OPTIONS)
    assert ok and bot.send_message.await_args.args[1] == "Ali & Vali"
    assert bot.send_message.await_args.kwargs["parse_mode"] is None


def test_card_is_plain_words():
    from src.services.core import delegation_view as view

    goal = "Aziz https://jonbranding.amocrm.ru/leads/detail/59900001 #59900001 ga taklif"
    body = view.card(row(goal=goal, criteria="Skrinshot https://t.me/x"), {"action": "savol", "note": "ertaga?"}, NOW)
    assert '">Aziz</a> ga taklif (Tetamura)' in body
    assert "Mezon" not in body and "#59900001" not in body and "Toshkent —" not in body
    assert "Qabul sharti: Skrinshot" in body and "savol berdi: «ertaga?»" in body
    assert "Keyingi qadam (Tetamura)" in body


def test_nazorat_list_has_no_raw_codes(jobs):
    body = h.command(1, "list", "nazorat", "", lambda x: x == 1)[1]
    assert body.startswith("1. maket (Test)") and "<code>/v 1</code>" in body
    assert "#1" not in body
