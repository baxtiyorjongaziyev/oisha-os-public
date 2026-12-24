from datetime import datetime

from src.services.core import sales_reminders as sr
from src.time_utils import get_local_timezone

NOW = datetime(2026, 12, 8, 18, 26, tzinfo=get_local_timezone())

CARD = (
    "🔥 YANGI FACEBOOK LEAD\n👤 Mijoz: Ravshan\n"
    "🧾 AmoCRM: #59900017 (https://jonbranding.amocrm.ru/leads/detail/59900017)"
)


def test_extract_lead_id_from_card():
    assert sr.extract_lead_id(CARD) == 59900017
    assert sr.extract_lead_id("", "salom") is None


def test_parse_explicit_and_call_reminders():
    raw = (
        'ok {"reminders": ['
        '{"remind_at": "2026-12-09 09:00", "call_at": null, "text": "Ravshanga 10:00 da qoʻngʻiroq"},'
        '{"remind_at": "2026-12-09 09:45", "call_at": "2026-12-09 10:00", "text": "Ravshan bilan aloqa"}'
        "]}"
    )
    out = sr.parse_llm_reminders(raw, NOW)
    assert [r.remind_at.strftime("%d %H:%M") for r in out] == ["09 09:00", "09 09:45"]
    assert out[0].call_at is None
    assert out[1].call_at.hour == 10


def test_parse_rejects_past_garbage_and_empty():
    assert sr.parse_llm_reminders("no json", NOW) == []
    assert sr.parse_llm_reminders('{"reminders": []}', NOW) == []
    past = '{"reminders": [{"remind_at": "2026-12-01 09:00", "text": "x"}]}'
    assert sr.parse_llm_reminders(past, NOW) == []
    bad = '{"reminders": [{"remind_at": "ertaga", "text": "x"}, {"remind_at": "2026-12-09 09:00", "text": ""}]}'
    assert sr.parse_llm_reminders(bad, NOW) == []


def test_format_reminder_mentions_and_links():
    text = sr.format_reminder(
        {"user_id": 42, "user_name": "Tetamura", "text": "Ravshanga <qoʻngʻiroq>", "lead_id": 59900017}
    )
    assert 'tg://user?id=42' in text
    assert "&lt;qoʻngʻiroq&gt;" in text
    assert "leads/detail/59900017" in text


def test_inferred_time_never_sets_call_at():
    raw = ('{"reminders": [{"remind_at": "2026-12-09 09:30", "call_at": "2026-12-09 10:00", '
           '"inferred": true, "text": "Ravshan bilan bogʻlanish"}]}')
    (r,) = sr.parse_llm_reminders(raw, NOW)
    assert r.inferred and r.call_at is None


def test_past_advance_reminder_kept_when_call_still_ahead():
    raw = ('{"reminders": [{"remind_at": "2026-12-08 18:20", "call_at": "2026-12-08 18:35", '
           '"text": "Qoʻngʻiroq"}]}')
    (r,) = sr.parse_llm_reminders(raw, NOW)
    assert r.remind_at == NOW and r.call_at.minute == 35


def test_next_state_retries_then_fails():
    sql, params = sr.next_state_sql({"id": 7, "attempts": 0}, False, 1000)
    assert "remind_at" in sql and params == [1, 1000 + sr.RETRY_SECONDS, 7]
    sql, params = sr.next_state_sql({"id": 7, "attempts": sr.MAX_ATTEMPTS - 1}, False, 1000)
    assert "'failed'" in sql
    sql, _ = sr.next_state_sql({"id": 7, "attempts": 0}, True, 1000)
    assert "'sent'" in sql


def test_inferred_label_in_message():
    text = sr.format_reminder({"user_id": 1, "user_name": "S", "text": "x", "inferred": 1})
    assert "aniq kelishilmagan" in text
