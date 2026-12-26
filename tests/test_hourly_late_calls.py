"""Moizvonkiga kechikib kelgan qoʻngʻiroqlar soatlik hisobotda (sintetik maʼlumot)."""
from datetime import datetime
from zoneinfo import ZoneInfo

import scripts.hourly_sales_control as hsc
from src.services.call_analytics import call_arrival as ca

TZ = ZoneInfo("Asia/Tashkent")
A, B, C = "sigmona@jonbranding.uz", "omeganzerin@jonbranding.uz", "tetamura@jonbranding.uz"
NAMES = {A: "Sigmon", B: "Omeganzerin", C: "Tetamura"}
DAY = "2026-12-26"


def at(hour, minute=0):
    return datetime(2026, 12, 26, hour, minute, tzinfo=TZ)


def call(cid, account, when, answered=0, duration=0, phone="+998900001234"):
    return {"id": cid, "user_account": account, "start_time": int(when.timestamp()), "direction": 1,
            "answered": answered, "duration": duration, "client_number": phone}


def section(text, name):
    return text.split(f"<b>{name}</b>")[1].split("\n<b>")[0]


# 26-dekabr shakli: A telefoni 11:39–12:30 qoʻngʻiroqlarini 12:46 da, B telefoni 10:34 dagini 12:09 da yuborgan.
CALLS_A = [call(i, A, at(11, 40 + i)) for i in range(1, 13)] + [call(20, A, at(12, 4)), call(21, A, at(12, 30))]
CALLS_B = [call(30, B, at(10, 34)), call(31, B, at(12, 9))]


def test_no_data_is_not_reported_as_zero():
    body = section(hsc.render([], NAMES, at(12), None, {}), "Sigmon")
    assert "hali maʼlumot kelmadi" in body and "Мои Звонки" in body
    assert "0 urinish" not in body and "qoldi: 50" not in body
    assert "Uchrashuv: 0/3" in body  # amoCRM qatorlari joyida qoladi


def test_late_calls_are_counted_and_named():
    seen = ca.Seen(int(at(12).timestamp()), frozenset())
    text = hsc.render(CALLS_A + CALLS_B, NAMES, at(14), None, {}, seen=seen)
    a, b, c = (section(text, n) for n in ("Sigmon", "Omeganzerin", "Tetamura"))
    assert "Kun boshidan: 14 urinish" in a and "12:00–14:00: 2 urinish" in a
    assert "⏳ 12 ta qoʻngʻiroq (11:41–11:52) ilovadan kechikib keldi" in a
    assert "Oxirgi kelgan qoʻngʻiroq: 12:30." in a
    assert "⏳ 1 ta qoʻngʻiroq (10:34) ilovadan" in b and "12:00–14:00: 1 urinish" in b
    assert "hali maʼlumot kelmadi" in c


def test_on_time_calls_are_not_marked_late():
    first = [call(1, A, at(11, 10)), call(2, A, at(11, 50), 1, 200)]
    seen = ca.Seen(int(at(12).timestamp()), frozenset({"1", "2"}))
    body = section(hsc.render([*first, call(3, A, at(12, 20))], NAMES, at(14), None, {}, seen=seen), "Sigmon")
    assert "kechikib" not in body and "Kun boshidan: 3 urinish" in body


def test_without_state_nothing_is_claimed_late():
    body = section(hsc.render(CALLS_A, NAMES, at(14), None, {}), "Sigmon")
    assert "kechikib" not in body and "Kun boshidan: 14 urinish" in body


def test_one_hour_window_keeps_old_label():
    body = section(hsc.render([call(1, A, at(14, 30), 1, 240)], NAMES, at(15), None, {}), "Sigmon")
    assert "Soatda: 1 urinish · 1 javobli suhbat · 4.0 daqiqa." in body and "≥3 daqiqa: 1/50" in body


def test_state_round_trip_day_change_and_damage(tmp_path):
    path = str(tmp_path / "seen.json")
    assert ca.load_seen(DAY, path) is None
    assert ca.save_seen(DAY, 100, CALLS_B, path)
    assert ca.load_seen(DAY, path) == ca.Seen(100, frozenset({"30", "31"}))
    assert ca.load_seen("2026-12-27", path) is None
    (tmp_path / "seen.json").write_text("{", encoding="utf-8")
    assert ca.load_seen(DAY, path) is None
    assert ca.save_seen(DAY, 1, [], str(tmp_path / "yoʻq" / "seen.json")) is False


def _run_main(monkeypatch, calls, end, argv=()):
    sent = []

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return end.replace(minute=5)

    monkeypatch.setattr(hsc, "datetime", Clock)
    monkeypatch.setattr(hsc, "load_roster", lambda: NAMES)
    monkeypatch.setattr(hsc, "load_excludes", lambda: [])
    monkeypatch.setattr(hsc, "fetch", lambda a, b: [c for c in calls if a <= c["start_time"] < b])
    monkeypatch.setattr(hsc, "fetch_crm_outcomes", lambda a, b: {})
    monkeypatch.setattr(hsc, "ownership_mode", lambda: "off")
    monkeypatch.setattr(hsc, "send_telegram", lambda token, chat, text, topic: sent.append(text))
    monkeypatch.setenv("BOT_TOKEN", "test")
    monkeypatch.setattr(hsc.sys, "argv", ["hourly", *argv])
    hsc.main()
    return "\n".join(sent)


def test_day_replay_through_main(monkeypatch, tmp_path):
    path = str(tmp_path / "seen.json")
    monkeypatch.setattr(hsc, "load_seen", lambda day: ca.load_seen(day, path))
    monkeypatch.setattr(hsc, "save_seen", lambda day, until, calls: ca.save_seen(day, until, calls, path))
    for hour in (10, 11, 12):  # telefon hali hech narsa yubormagan
        text = _run_main(monkeypatch, [], at(hour))
        assert "0 urinish" not in text and text.count("hali maʼlumot kelmadi") == 3
    text = _run_main(monkeypatch, CALLS_A + CALLS_B, at(14))
    assert "⏳ 12 ta qoʻngʻiroq (11:41–11:52)" in text
    text = _run_main(monkeypatch, CALLS_A + CALLS_B, at(15))
    assert "kechikib" not in text and "Kun boshidan: 14 urinish" in text


def test_dry_run_does_not_touch_state(monkeypatch):
    saved = []
    monkeypatch.setattr(hsc, "load_seen", lambda day: None)
    monkeypatch.setattr(hsc, "save_seen", lambda *a: saved.append(a))
    assert _run_main(monkeypatch, CALLS_A, at(14), ["--dry-run"]) == "" and saved == []
