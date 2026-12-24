"""Xodim botga "menga eslat" yozganda eslatma haqiqatan saqlanishi va yuborilishi."""

import asyncio
from datetime import datetime
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from src.services.core import reminder_requests as rr
from src.services.core import sales_reminders as sr
from src.time_utils import get_local_timezone

TZ = get_local_timezone()
NOW = datetime(2026, 12, 15, 15, 52, tzinfo=TZ)  # skrinshotdagi vaqt


def _req(text, replied=""):
    return rr.ReminderRequest(chat_id=777, thread_id=12, message_id=99, user_id=42,
                              user_name="Tetamura", text=text, replied_text=replied)


# --- vaqtni aniqlash -------------------------------------------------------

def test_relative_hours_and_minutes():
    at = rr.parse_when("Oisha salom 2 soatdan keyin Muhabbat opaga telefon qilishim kerak menga eslat", NOW)
    assert at == datetime(2026, 12, 15, 17, 52, tzinfo=TZ)
    at = rr.parse_when("Testamjon aka bilan bogʻlanishim kerak 30 minutdan keyin", NOW)
    assert at == datetime(2026, 12, 15, 16, 22, tzinfo=TZ)
    at = rr.parse_when("sevara kenjayevaga 1 soatdan keyin aloqaga chiqishim kerak", NOW)
    assert at.hour == 16 and at.minute == 52
    assert rr.parse_when("yarim soatdan keyin eslat", NOW).minute == 22
    assert rr.parse_when("ikki soatdan song eslat", NOW).hour == 17


def test_word_ending_in_on_is_not_ten_hours():
    # "telefon" oxiridagi "on" 10 soat deb oʻqilmasin
    assert rr.parse_when("telefon soatdan keyin", NOW) is None


def test_absolute_tomorrow_with_link():
    text = ("https://jonbranding.amocrm.ru/leads/detail/59900016 shu lidni menga ertaga "
            "ertalab soat 11 ga eslatma qilib qayta jonat")
    assert rr.parse_when(text, NOW) == datetime(2026, 12, 16, 11, 0, tzinfo=TZ)


def test_absolute_today_past_rolls_to_tomorrow_and_evening():
    assert rr.parse_when("soat 9 da eslat", NOW) == datetime(2026, 12, 16, 9, 0, tzinfo=TZ)
    assert rr.parse_when("bugun 17:30 da eslat", NOW) == datetime(2026, 12, 15, 17, 30, tzinfo=TZ)
    assert rr.parse_when("kechqurun soat 7 da eslat", NOW).hour == 19


def test_format_when():
    assert rr.format_when(datetime(2026, 12, 15, 17, 52, tzinfo=TZ), NOW) == "bugun soat 17:52"
    assert rr.format_when(datetime(2026, 12, 16, 11, 0, tzinfo=TZ), NOW) == "ertaga soat 11:00"
    assert rr.format_when(datetime(2026, 12, 18, 9, 5, tzinfo=TZ), NOW) == "18-dekabr soat 09:05"


def test_request_detection():
    assert rr.looks_like_request("menga eslat")
    assert rr.looks_like_request("yana bitta bildirishnoma berishing kerak")
    assert rr.looks_like_request("esimga sol")
    assert not rr.looks_like_request("salom Oisha")
    assert not rr.looks_like_request("sevara kenjayeva bor crm da")


# --- toʻliq oqim ------------------------------------------------------------

def test_handle_saves_reminder_and_confirms_exact_time():
    save = AsyncMock(return_value=1)
    with patch.object(sr, "save_reminders", save), \
         patch.object(sr, "extract_reminders", AsyncMock(side_effect=AssertionError("LLM kerak emas"))):
        out = asyncio.run(rr.handle(_req("2 soatdan keyin Muhabbat opaga telefon qilishim kerak menga eslat"), NOW))
    assert "bugun soat 17:52" in out
    assert "Muhabbat opaga" in out
    kwargs = save.call_args.kwargs
    assert kwargs["chat_id"] == 777 and kwargs["thread_id"] == 12 and kwargs["user_id"] == 42
    (rem,) = kwargs["reminders"]
    assert rem.remind_at == datetime(2026, 12, 15, 17, 52, tzinfo=TZ)


def test_handle_with_lead_link_creates_crm_task():
    crm = AsyncMock(return_value=(True, ""))
    with patch.object(sr, "save_reminders", AsyncMock(return_value=1)), \
         patch.object(sr, "_create_crm_task", crm):
        out = asyncio.run(rr.handle(_req(
            "https://jonbranding.amocrm.ru/leads/detail/59900016 shu lidni ertaga soat 11 ga eslat"), NOW))
    assert crm.call_args.args[0] == 59900016
    assert crm.call_args.args[1] == datetime(2026, 12, 16, 11, 0, tzinfo=TZ)
    assert "59900016" in out and "vazifa ham qoʻyildi" in out


def test_handle_crm_failure_still_promises_telegram():
    with patch.object(sr, "save_reminders", AsyncMock(return_value=1)), \
         patch.object(sr, "_create_crm_task", AsyncMock(return_value=(False, "lead_closed_for_tasks"))):
        out = asyncio.run(rr.handle(_req("#59900016 ertaga soat 11 da eslat"), NOW))
    assert "qoʻyib boʻlmadi" in out and "Telegramda albatta eslataman" in out


def test_handle_without_time_uses_llm_then_asks():
    with patch.object(sr, "extract_reminders", AsyncMock(return_value=[])), \
         patch.object(sr, "save_reminders", AsyncMock()) as save:
        out = asyncio.run(rr.handle(_req("bildirishnoma jonatolmaysanmi"), NOW))
    assert "vaqtini aniq yozing" in out
    save.assert_not_called()


def test_handle_ignores_normal_messages():
    assert asyncio.run(rr.handle(_req("crm da Testamjon aka bor"), NOW)) is None


def test_handle_db_error_is_honest():
    with patch.object(sr, "save_reminders", AsyncMock(side_effect=RuntimeError("db"))):
        out = asyncio.run(rr.handle(_req("30 minutdan keyin eslat"), NOW))
    assert "xatolik" in out


def test_request_from_message_reads_topic_and_reply():
    msg = NS(chat=NS(id=777), message_id=99, message_thread_id=12, from_user=NS(id=42),
             reply_to_message=NS(text="lid #59900017", caption=None))
    req = rr.request_from_message(msg, "Tetamura", "eslat")
    assert (req.chat_id, req.thread_id, req.message_id, req.user_id) == (777, 12, 99, 42)
    assert req.replied_text == "lid #59900017"


# --- yuborish ---------------------------------------------------------------

def test_send_retries_without_topic_when_telegram_rejects_it():
    calls = []

    def fake_post(token, payload):
        calls.append(payload)
        return 400 if "message_thread_id" in payload else 200

    row = {"id": 1, "chat_id": 777, "thread_id": 12, "reply_to_msg_id": 99,
           "user_id": 42, "user_name": "Tetamura", "text": "Muhabbat opaga qoʻngʻiroq"}
    assert sr._send("t", row, post=fake_post) is True
    assert len(calls) == 2 and "message_thread_id" not in calls[1]


def test_send_reports_failure():
    row = {"id": 1, "chat_id": 777, "user_id": 42, "user_name": "S", "text": "x"}
    assert sr._send("t", row, post=lambda t, p: 403) is False


def test_team_dm_reminder_skips_ai_card():
    from src.handlers import team_dm_reply

    handlers = []
    dp = NS(message=NS(register=lambda fn, *flt: handlers.append(fn)))
    controller = NS(get_response=AsyncMock(return_value="📋 Eslatma oʻrnatish ..."))
    team_dm_reply.register_team_dm_handlers(dp, msg_controller=controller, is_admin=lambda uid: False)
    answer = AsyncMock()
    msg = NS(text="30 minutdan keyin eslat", caption=None, chat=NS(id=777, type="private"),
             message_id=99, message_thread_id=None, reply_to_message=None,
             from_user=NS(id=42, first_name="Tetamura", username="s", is_bot=False), answer=answer)
    with patch.object(rr, "handle", AsyncMock(return_value="✅ Eslatma qoʻyildi")):
        asyncio.run(handlers[0](msg))
    controller.get_response.assert_not_called()
    assert "Eslatma qoʻyildi" in answer.call_args.args[0]


def test_review_fixes_composite_duration_dates_flag_and_reply():
    assert rr.parse_when("1 soat 30 minutdan keyin eslat", NOW) == datetime(2026, 12, 15, 17, 22, tzinfo=TZ)
    assert rr.parse_when("1 soat yarimdan keyin eslat", NOW) == datetime(2026, 12, 15, 17, 22, tzinfo=TZ)
    assert rr.parse_when("18-dekabr soat 10 da eslat", NOW) is None
    assert rr.parse_when("juma kuni soat 10 da eslat", NOW) is None
    with patch.dict("os.environ", {"SALES_REMINDERS": "0"}):
        assert asyncio.run(rr.handle(_req("30 minutdan keyin eslat"), NOW)) is None
    save = AsyncMock(return_value=1)
    with patch.object(sr, "save_reminders", save):
        asyncio.run(rr.handle(_req("30 minutdan keyin eslat", replied="Ravshanga KP yuborish"), NOW))
    assert "Ravshanga KP yuborish" in save.call_args.kwargs["reminders"][0].text


def test_dotted_clock_and_unrelated_duration():
    assert rr.parse_when("bugun soat 17.30 da eslat", NOW) == datetime(2026, 12, 15, 17, 30, tzinfo=TZ)
    assert rr.parse_when("18.12.2026 soat 10 da eslat", NOW) is None
    assert rr.parse_when("18/12 soat 10 da eslat", NOW) is None
    at = rr.parse_when("2 soatlik uchrashuvni 30 minutdan keyin eslat", NOW)
    assert at == datetime(2026, 12, 15, 16, 22, tzinfo=TZ)
    assert rr.parse_when("1 soat va 15 minutdan keyin eslat", NOW).minute == 7


def test_comma_between_duration_pieces():
    assert rr.parse_when("1 soat, 30 minutdan keyin eslat", NOW) == datetime(2026, 12, 15, 17, 22, tzinfo=TZ)
    assert rr.parse_when("1 soat, va 30 minutdan keyin eslat", NOW).minute == 22
    # boshqa soʻz bilan ajralgan muddat hali ham qoʻshilmaydi
    at = rr.parse_when("2 soatlik, uchrashuvni 30 minutdan keyin eslat", NOW)
    assert at == datetime(2026, 12, 15, 16, 22, tzinfo=TZ)
