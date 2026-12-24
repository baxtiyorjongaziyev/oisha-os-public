import asyncio
from datetime import datetime

from src.services.core.checkin_composer import compose_checkin
from src.services.core.sales_coach_reply import coach_reply
from src.services.core.staff_schedule import current_block, is_in_office, schedule_prompt

# 2026-12-21 = Dushanba
MON, TUE, WED, FRI, SAT, SUN = 21, 22, 23, 25, 26, 27


def at(day: int, hh: int, mm: int = 0) -> datetime:
    return datetime(2026, 12, day, hh, mm)


def test_tetamura_not_in_office_during_class_and_commute():
    assert not is_in_office("tetamura", at(MON, 11))
    assert not is_in_office("tetamura", at(MON, 13))
    assert not is_in_office("tetamura", at(MON, 14))  # yoʼlda, ofis 14:35 dan
    assert is_in_office("tetamura", at(MON, 15))
    assert not is_in_office("tetamura", at(WED, 14))
    assert not is_in_office("tetamura", at(WED, 16))
    assert not is_in_office("tetamura", at(WED, 17))  # ofis 17:35 dan
    assert is_in_office("tetamura", at(WED, 18))
    assert is_in_office("tetamura", at(FRI, 11))
    assert not is_in_office("tetamura", at(FRI, 12))
    assert not is_in_office("tetamura", at(FRI, 15))
    assert not is_in_office("tetamura", at(FRI, 16))  # ofis 16:05 dan
    assert is_in_office("tetamura", at(FRI, 17))


def test_tetamura_office_days_and_bounds():
    assert all(is_in_office("tetamura", at(TUE, h)) for h in range(10, 20))
    assert is_in_office("tetamura", at(SAT, 17))
    assert not is_in_office("tetamura", at(SAT, 18))
    assert not is_in_office("tetamura", at(SUN, 12))


def test_reps_without_schedule_unaffected():
    assert is_in_office("sigmon", at(MON, 11))
    assert schedule_prompt("sigmon", at(MON, 11)) == ""


def test_schedule_prompt_mentions_class_and_rules():
    text = schedule_prompt("tetamura", at(MON, 12))
    assert "Dushanba: dars 11:00–13:50, ofis 14:35–19:00" in text
    assert "Seshanba va Payshanba" in text
    assert "javob kutilmaydi" in text
    assert "Hozir (Dushanba 12:00): darsda." in text
    assert current_block("tetamura", at(TUE, 12))[0] == "office"


def test_send_checkin_skips_tetamura_in_class(monkeypatch):
    from src.schedulers import remote_staff_checkin_scheduler as sched

    class Bot:
        sent = []

        async def send_message(self, *a, **k):
            self.sent.append(a)

    bot = Bot()
    ok = asyncio.run(
        sched.send_remote_checkin(bot, now_fn=lambda: at(MON, 12), rep_key="tetamura", seller_name="Tetamura", tg_handle="")
    )
    assert ok is False and bot.sent == []


def test_schedule_note_reaches_prompts():
    seen = {}

    async def gen(prompt, **kw):
        seen["p"] = prompt
        return "Bugun rejangiz qanday, birga koʼrib chiqamizmi?"

    note = schedule_prompt("tetamura", at(MON, 15))
    asyncio.run(compose_checkin("Tetamura", at(MON, 15), None, context={}, generate=gen, schedule_note=note))
    assert "haftalik jadvali" in seen["p"]
    asyncio.run(coach_reply("Tetamura", "salom", "check-in", generate=gen, schedule_note=note))
    assert "haftalik jadvali" in seen["p"]
