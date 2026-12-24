from datetime import datetime
from zoneinfo import ZoneInfo

from src.services.call_analytics import sales_control as sc

sc_tz = ZoneInfo("Asia/Tashkent")
T = int(datetime(2026, 12, 9, 15, 0, tzinfo=sc_tz).timestamp())
R = "sigmona@jonbranding.uz"


def call(phone, answered, ts, direction=1, account=R, **kw):
    return {"user_account": account, "client_number": phone, "answered": answered, "direction": direction, "start_time": ts, "duration": 200 if answered else 0, **kw}


def test_retry_answered_later_is_reached_not_pending():
    calls = [call("+998901112233", 0, T - 3000), call("998901112233", 1, T - 100)]
    s = sc.phone_summary(calls, calls)
    assert (s.clients, s.reached, s.recovered, s.pending) == (1, 1, 1, [])


def test_unanswered_number_is_pending_with_attempts():
    calls = [call("998907777777", 0, T - 3000), call("998907777777", 0, T - 100, client_name="Botir")]
    s = sc.phone_summary(calls, calls)
    assert s.reached == 0 and len(s.pending) == 1
    assert s.pending[0]["attempts"] == 2 and s.pending[0]["name"] == "Botir"


def test_reached_by_teammate_not_pending_and_incoming_first():
    mine = [call("998901111111", 0, T - 100), call("998902222222", 0, T - 50, direction=0), call("998903333333", 0, T - 10)]
    other = call("998901111111", 1, T, account="tetamura@jonbranding.uz")
    s = sc.phone_summary(mine, [*mine, other])
    assert [p["phone"] for p in s.pending] == ["902222222", "903333333"]
    assert s.pending[0]["incoming"] is True


def lead(lid, seller=None, created=T - 7200, status=sc.ST_NEW, pipeline=sc.PIPELINE_ID):
    ld = {"id": lid, "name": f"L{lid}", "created_at": created, "status_id": status, "pipeline_id": pipeline}
    if seller:
        ld["custom_fields_values"] = [{"field_id": sc.SELLER_FIELD_ID, "values": [{"value": seller}]}]
    return ld


def status_ev(lid, status, ts=T - 600, pipeline=sc.PIPELINE_ID, by=1):
    return {"type": "lead_status_changed", "entity_id": lid, "created_at": ts, "created_by": by,
            "value_after": [{"lead_status": {"id": status, "pipeline_id": pipeline}}]}


def test_meetings_and_sales_by_seller_field():
    leads = {1: lead(1, "Sigmon"), 2: lead(2, "Sigmon"), 3: lead(3, "Tetamura"), 4: lead(4, "Tetamura", pipeline=99)}
    events = [status_ev(1, sc.ST_MEETING_AGREED), status_ev(1, sc.ST_MEETING_AGREED, T - 500),
              status_ev(2, sc.STATUS_WON), status_ev(3, sc.ST_MEETING_AGREED), status_ev(4, sc.STATUS_WON, pipeline=99)]
    out = sc.crm_outcomes(events, leads, [], T)
    assert (out["sigmona"].meetings, out["sigmona"].sales) == (1, 1)
    assert (out["tetamura"].meetings, out["tetamura"].sales) == (1, 0)


def test_speed_to_lead_and_waiting():
    fast = lead(1, "Sigmon", created=T - 3600)
    slow = lead(2, "Sigmon", created=T - 3600)
    waiting = lead(3, None, created=T - 1800)
    fresh = lead(4, None, created=T - 300)
    events = [
        {"type": "outgoing_call", "entity_id": 1, "created_at": T - 3600 + 300, "created_by": 5},
        {"type": "outgoing_chat_message", "entity_id": 2, "created_at": T - 3600 + 60, "created_by": sc.BOT_USER_ID},
        {"type": "lead_status_changed", "entity_id": 2, "created_at": T - 3600 + 90, "created_by": 5},
        {"type": "outgoing_call", "entity_id": 2, "created_at": T - 600, "created_by": 5},
    ]
    out = sc.crm_outcomes(events, {}, [fast, slow, waiting, fresh], T)
    r = out["sigmona"]
    assert (r.new_leads, r.fast) == (2, 1)
    assert r.touch_minutes == [5.0, 50.0]
    u = out[sc.UNASSIGNED]
    assert u.new_leads == 2 and [w[0] for w in u.waiting] == [3]
    assert (u.fresh, u.due) == (1, 1)


def test_shared_user_call_counts_and_synthetic_excluded():
    ld = lead(1, "Sigmon", created=T - 3600)
    fake = dict(lead(2, "Sigmon", created=T - 3600), name="Synthetic Test lead")
    events = [{"type": "outgoing_call", "entity_id": 1, "created_at": T - 3500, "created_by": sc.BOT_USER_ID},
              status_ev(2, sc.STATUS_WON)]
    out = sc.crm_outcomes(events, {2: fake}, [ld, fake], T)
    assert (out["sigmona"].new_leads, out["sigmona"].fast, out["sigmona"].sales) == (1, 1, 0)


def test_teammate_answer_counts_as_reached():
    mine = [call("998901111111", 0, T - 100)]
    other = call("998901111111", 1, T, account="tetamura@jonbranding.uz")
    s = sc.phone_summary(mine, [*mine, other])
    assert (s.clients, s.reached, s.pending) == (1, 1, [])


def test_fetch_returns_none_without_token(monkeypatch):
    monkeypatch.setattr(sc, "read_access_token", lambda: None)
    assert sc.fetch_crm_outcomes(0, 1) is None


def test_read_access_token_prefers_fresh_and_never_writes(tmp_path, monkeypatch):
    import json
    import time as _t

    monkeypatch.delenv("AMOCRM_ACCESS_TOKEN", raising=False)
    f = tmp_path / "t.json"
    f.write_text(json.dumps({"access_token": "file", "expires_at": int(_t.time()) + 3600}))
    monkeypatch.setattr("src.services.core.crm.amocrm.token_store.load_token_from_db",
                        lambda: {"access_token": "db", "expires_at": int(_t.time()) + 7200})
    saved = []
    monkeypatch.setattr("src.services.core.crm.amocrm.token_store.save_token_to_db", saved.append)
    assert sc.read_access_token(str(f)) == "db" and saved == []
    monkeypatch.setattr("src.services.core.crm.amocrm.token_store.load_token_from_db", lambda: None)
    f.write_text(json.dumps({"access_token": "old", "expires_at": int(_t.time()) - 10}))
    assert sc.read_access_token(str(f)) is None
    monkeypatch.setenv("AMOCRM_ACCESS_TOKEN", "long")
    assert sc.read_access_token(str(f)) == "long"


def test_fetch_uses_pages_and_handles_error():
    class Resp:
        def __init__(self, code, payload=None):
            self.status_code, self._p = code, payload or {}

        def raise_for_status(self):
            if self.status_code >= 400:
                raise RuntimeError("http")

        def json(self):
            return self._p

    class Session:
        def __init__(self, responses):
            self.headers, self.responses = {}, list(responses)

        def get(self, url, params, timeout):
            self.calls.append((url, dict(params)))
            return self.responses.pop(0)

    ev = status_ev(7, sc.ST_MEETING_AGREED)
    ev2 = status_ev(8, sc.STATUS_WON)
    ok = Session([
        Resp(200, {"_embedded": {"events": [ev]}, "_links": {"next": {"href": "x"}}}),
        Resp(200, {"_embedded": {"events": [ev2]}}),
        Resp(204),
        Resp(200, {"_embedded": {"leads": [lead(7, "Tetamura"), lead(8, "Sigmon")]}}),
    ])
    ok.calls = []
    out = sc.fetch_crm_outcomes(100, T, token="tok", session=ok, base="https://x")
    assert out["tetamura"].meetings == 1 and out["sigmona"].sales == 1
    assert ok.headers["Authorization"] == "Bearer tok"
    ev_url, ev_params = ok.calls[0]
    assert ev_url == "https://x/api/v4/events" and ev_params["filter[created_at][from]"] == 100
    assert ev_params["filter[entity]"] == "lead" and ev_params["filter[type][2]"] == "lead_status_changed"
    assert ok.calls[1][1]["page"] == 2
    assert ok.calls[2][0] == "https://x/api/v4/leads" and ok.calls[2][1]["filter[pipeline_id]"] == sc.PIPELINE_ID
    bad = Session([Resp(401)])
    bad.calls = []
    assert sc.fetch_crm_outcomes(0, T, token="tok", session=bad, base="https://x") is None


def test_hourly_render_uses_crm_and_retry_lines():
    from scripts.hourly_sales_control import render

    end = datetime(2026, 12, 9, 15, 0, tzinfo=sc_tz)
    calls = [call("998901112233", 0, T - 3000), call("998901112233", 1, T - 100), call("998907777777", 0, T - 60)]
    names = {R: "Sigmon"}
    crm = {"sigmona": sc.SellerCrm(meetings=2, waiting=[(5, "Mijoz <A>", 30)])}
    text = render(calls, names, end, None, crm)
    assert "Uchrashuv: 2/3 · Sotuv: 0/1" in text
    assert "1 tasi qayta qoʻngʻiroqda" in text and "↻ 998907777777" in text
    assert "leads/detail/5" in text and "Mijoz &lt;A&gt;" in text
    assert "tekshirilmagan" in render(calls, names, end, None, None)


def test_unassigned_won_listed_in_hourly():
    from scripts.hourly_sales_control import render

    leads = {8: lead(8, None)}
    out = sc.crm_outcomes([status_ev(8, sc.STATUS_WON)], leads, [], T)
    assert out[sc.UNASSIGNED].won == [(8, "L8")]
    end = datetime(2026, 12, 9, 15, 0, tzinfo=sc_tz)
    text = render([], {R: "Sigmon"}, end, None, out)
    assert "Sotuvchisiz sotuv" in text and "leads/detail/8" in text


def test_hourly_sla_does_not_count_anonymous_calls_as_new_or_fast():
    anonymous = dict(lead(1), name="Call to Номер не определён (Answered)")
    instagram = dict(lead(2), name="Instagram Direct telefon_tekshirilsin")
    numbered = dict(lead(3), name="Call to +998901234567 (Answered)")
    calls = [{"type": "outgoing_call", "entity_id": 1, "created_at": T - 7100, "created_by": 5}]
    out = sc.crm_outcomes(calls, {}, [anonymous, instagram, numbered], T)
    u = out[sc.UNASSIGNED]
    assert (u.new_leads, u.fast, u.due) == (2, 0, 2)
    assert {lid for lid, _, _ in u.waiting} == {2, 3}


def test_real_sales_evidence_overrides_anonymous_title():
    title = "Call to Номер не определен (Answered)"
    tagged = dict(lead(1), name=title, _embedded={"tags": [{"name": "Facebook Lead Ads"}]})
    qualified = dict(lead(2), name=title,
                     custom_fields_values=[{"field_code": "PHONE", "values": [{"value": "+998901234567"}]}])
    ordinary = dict(lead(3), name="Номер не определен")
    assert all(sc.is_real_lead(ld) for ld in (tagged, qualified, ordinary))
