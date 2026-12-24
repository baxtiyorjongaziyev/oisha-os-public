import asyncio
import datetime as dt

import pytest
from types import SimpleNamespace

import src.schedulers.speed_to_lead as stl
from src.services.core.marketing.seller_metrics import TZ


def test_first_connected_caller_overrides_assigned_seller(harness, monkeypatch):
    from src.services.core.crm import team_roster

    staff = SimpleNamespace(moizvonki_emails=("rep@example.test",), tg_user_id=55,
                            name="Test", slug="test", amocrm_user_id=22)
    monkeypatch.setattr(team_roster, "get_active_staff", lambda **kw: [staff])
    stamp = _ago(25)
    call = dict(db_call_id=92, start_time=stamp, duration=31, answered=1, user_account="rep@example.test")
    note = _call(stamp, 31)
    note["params"].update(source="moizvonkiru", uniq="92")
    monkeypatch.setattr(stl.touchmod, "_call_history", lambda ts: [call])
    texts = []

    async def capture(action, text, lead_id):
        texts.append(text)
        return True

    monkeypatch.setattr(stl, "_send", capture)
    stl.save_state({"since": _ago(600), "leads": {}}, NOW)
    amo = _FakeAmo([{"id": 1, "created_at": _ago(30), "status_id": 1, "responsible_user_id": 7}], {})
    chat = {"type": "outgoing_chat_message", "created_by": 7, "created_at": _ago(21)}
    _run(amo, {1: [chat]}, monkeypatch, notes={1: [_call(_ago(26), 0), note]})
    assert "tg://user?id=55" in texts[0] and "Barakalla" in texts[0]
    assert "tg://user?id=77" in asyncio.run(stl.touchmod.responder([chat], 99, {7: 77}))
    assert not asyncio.run(stl.touchmod.responder([chat], 7, {7: 77}))
    call["db_call_id"] = 93
    assert stl.touchmod.call_staff(note) is None
    assert "belgilanmagan" not in stl.build_text("answered", {"id": 1}, "", 111)

# Seshanba 2026-10-27 10:00 Toshkent — ish vaqti
NOW = dt.datetime(2026, 10, 27, 10, 0, tzinfo=TZ).timestamp()


def _ago(minutes):
    return int(NOW - minutes * 60)


def test_decide_ladder():
    assert stl.decide(stl.STAGE_NONE, _ago(10), None, NOW) is None
    assert stl.decide(stl.STAGE_NONE, _ago(20), None, NOW) == "remind"
    assert stl.decide(stl.STAGE_REMINDED, _ago(20), None, NOW) is None
    assert stl.decide(stl.STAGE_REMINDED, _ago(50), None, NOW) == "escalate"
    assert stl.decide(stl.STAGE_NONE, _ago(50), None, NOW) == "escalate"
    assert stl.decide(stl.STAGE_ESCALATED, _ago(90), None, NOW) is None
    assert stl.decide(stl.STAGE_REMINDED, _ago(20), _ago(1), NOW) == "answered"
    assert stl.decide(stl.STAGE_DONE, _ago(90), None, NOW) is None


def test_night_lead_waits_until_morning():
    # Dushanba 22:00 da kelgan lid — Seshanba 09:10 da faqat 10 ish daqiqasi
    created = int(dt.datetime(2026, 10, 26, 22, 0, tzinfo=TZ).timestamp())
    now = dt.datetime(2026, 10, 27, 9, 10, tzinfo=TZ).timestamp()
    assert stl.decide(stl.STAGE_NONE, created, None, now) is None
    assert not stl.is_work_time(dt.datetime(2026, 10, 26, 22, 0, tzinfo=TZ).timestamp())
    assert stl.is_work_time(now)


def test_seller_map_and_mention():
    m = stl.parse_seller_map("111:222, bad, 333:x ,444:555")
    assert m == {111: 222, 444: 555}
    assert 'tg://user?id=222' in stl.seller_mention(111, "Ali <x>", m)
    assert "&lt;x&gt;" in stl.seller_mention(111, "Ali <x>", m)
    assert stl.seller_mention(999, "Vali", m) == "<b>Vali</b>"
    assert "belgilanmagan" in stl.seller_mention(stl.BOT_RESPONSIBLE_USER_ID, "bot", m)


def test_candidate_leads_filters_backlog_closed_done():
    state = {"since": _ago(60), "leads": {"5": {"stage": stl.STAGE_DONE}}}
    leads = [
        {"id": 1, "created_at": _ago(30), "status_id": 1},
        {"id": 2, "created_at": _ago(120), "status_id": 1},   # since dan oldin
        {"id": 3, "created_at": _ago(30), "status_id": 142},  # yopilgan
        {"id": 5, "created_at": _ago(30), "status_id": 1},    # tugagan
    ]
    assert [l["id"] for l in stl.candidate_leads(leads, state, NOW)] == [1]


class _FakeAmo:
    def __init__(self, leads, events):
        self.leads, self.events = leads, events

    async def get_leads(self, **_):
        return self.leads

    def get_user_name(self, uid):
        return "Tetamura"


@pytest.fixture
def harness(tmp_path, monkeypatch):
    monkeypatch.setattr(stl, "_STATE_FILE", tmp_path / "state.json")
    sent = []

    async def fake_send(action, text, lead_id):
        sent.append((action, lead_id))
        return True

    monkeypatch.setattr(stl, "_send", fake_send)
    return sent


def _run(amo, events, monkeypatch, now=NOW, notes=None):
    async def fake_events(_amo, lead_id):
        return events.get(lead_id, [])

    async def fake_notes(_amo, lead):
        return (notes or {}).get(lead["id"], [])

    import src.schedulers.speed_to_lead_touch as touchmod
    import src.services.core.marketing.attribution_sync as sync
    monkeypatch.setattr(sync, "_fetch_lead_events", fake_events)
    monkeypatch.setattr(touchmod, "fetch_call_notes", fake_notes)
    return asyncio.run(stl.check_once(amo, now=now))


def _call(at, duration):
    return {"note_type": "call_out", "created_at": int(at), "params": {"duration": duration}}


def test_first_run_sets_baseline_without_alerts(harness, monkeypatch):
    amo = _FakeAmo([{"id": 1, "created_at": _ago(30), "status_id": 1, "responsible_user_id": 7}], {})
    assert _run(amo, {}, monkeypatch) == 0
    assert harness == []
    assert stl.load_state()["since"] == NOW


def test_full_ladder_then_answered(harness, monkeypatch):
    stl.save_state({"since": _ago(600), "leads": {}}, NOW)
    lead = {"id": 1, "created_at": _ago(20), "status_id": 1, "responsible_user_id": 7}
    amo = _FakeAmo([lead], {})
    _run(amo, {}, monkeypatch)
    assert harness == [("remind", 1)]
    _run(amo, {}, monkeypatch)  # takror yo'q
    assert harness == [("remind", 1)]
    _run(amo, {}, monkeypatch, now=NOW + 30 * 60)
    assert harness[-1] == ("escalate", 1)
    # ulanmagan qoʻngʻiroq va bosqich oʻzgarishi — javob emas
    missed = {1: [_call(NOW + 33 * 60, 0)]}
    moved = {1: [{"type": "lead_status_changed", "created_by": 7, "created_at": int(NOW + 34 * 60)}]}
    _run(amo, moved, monkeypatch, now=NOW + 36 * 60, notes=missed)
    assert harness[-1] == ("escalate", 1)
    _run(amo, {}, monkeypatch, now=NOW + 40 * 60, notes={1: [_call(NOW + 35 * 60, 42)]})
    assert harness[-1] == ("answered", 1)
    assert stl.load_state()["leads"]["1"]["stage"] == stl.STAGE_DONE


@pytest.mark.parametrize("seconds", [300, 900, 901])
def test_timely_answer_praised_once(harness, monkeypatch, seconds):
    stl.save_state({"since": _ago(600), "leads": {}}, NOW)
    chat = [{"type": "outgoing_chat_message", "created_by": 7, "created_at": _ago(30) + seconds}]
    amo = _FakeAmo([{"id": 1, "created_at": _ago(30), "status_id": 1, "responsible_user_id": 7}], {})
    _run(amo, {1: chat}, monkeypatch)
    _run(amo, {1: chat}, monkeypatch)
    assert harness == ([("answered", 1)] if seconds <= 900 else [])
    assert stl.load_state()["leads"]["1"]["stage"] == stl.STAGE_DONE


def test_duration_title_and_late_warning():
    from src.schedulers import speed_to_lead_touch as t

    assert t.format_duration(205) == "3 soat 25 daqiqa"
    assert t.format_duration(1505) == "1 kun 1 soat 5 daqiqa"
    assert t.format_duration(60) == "1 soat" and t.format_duration(0.4) == "1 daqiqadan kam"
    assert t.clean_title("Одил |", 5) == "Одил" and t.clean_title("", 5) == "Lid #5"
    late = stl.build_text("answered", {"id": 1, "name": "Одил |"}, "<b>Sigmon</b>", 205)
    assert late.startswith("⚠️") and "3 soat 25 daqiqada" in late and "|" not in late
    assert "Barakalla, Sigmon!" in stl.build_text("answered", {"id": 1}, "Sigmon", 15)
    quick = stl.build_text("answered", {"id": 1}, "", 0.5)
    assert "Barakalla, jamoa!" in quick and "bir daqiqaga yetmay" in quick


def test_bot_rules_for_touch():
    from src.schedulers import speed_to_lead_touch as t

    created = 1000
    assert t.connected_call_ts([_call(1100, 0), _call(1200, 31)], created) == 1200
    assert t.connected_call_ts([_call(900, 50)], created) is None  # liddan oldin
    assert t.human_chat_ts([{"type": "outgoing_chat_message", "created_by": 0, "created_at": 1100}], created) is None


def test_mention_uses_seller_field(monkeypatch):
    from src.schedulers import speed_to_lead_touch as t
    from src.services.core.crm import seller_field

    lead = {"id": 1, "responsible_user_id": stl.BOT_RESPONSIBLE_USER_ID,
            "custom_fields_values": [{"field_id": seller_field.SELLER_FIELD_ID, "values": [{"value": "Sigmon"}]}]}
    mention = stl.lead_mention(lead, "Sotuv boʻlimi", {})
    assert ">Sigmon<" in mention and "belgilanmagan" not in mention
    assert "belgilanmagan" in stl.lead_mention({"id": 2, "responsible_user_id": stl.BOT_RESPONSIBLE_USER_ID}, "", {})
    assert t.lead_seller({"id": 3}) is None


def test_anonymous_call_artifact_never_enters_sla_candidates():
    names = ["Call to Номер не определен (Answered)",
             "Call FROM Номер не определён (Missed)",
             "Call to Number unknown (Answered)",
             "Call to +998901234567 (Answered)",
             "Instagram Direct telefon_tekshirilsin", "Mijoz"]
    leads = [dict(id=i + 1, name=name, created_at=_ago(30), status_id=1)
             for i, name in enumerate(names)]
    state = {"since": _ago(60), "leads": {}}
    assert [lead["id"] for lead in stl.candidate_leads(leads, state, NOW)] == [4, 5, 6]
