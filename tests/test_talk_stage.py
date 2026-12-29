import asyncio
import json
import sqlite3

from src.services.call_analytics import talk_stage as ts
from src.services.call_analytics.crm_automation_config import STATUS_ALOQA, STATUS_KVALIFIKATSIYA
from tests.test_seller_ownership import DAY, PHONE, T, Resp, contact, lead

HOUR = 3600


def talk(seconds, ago=2 * DAY, answered=1, phone=PHONE):
    return {"client_number": phone, "answered": answered, "start_time": T - ago, "duration": seconds,
            "db_call_id": seconds}


def analysis(call_id, outcome):
    """Testda qoʻngʻiroq ID si uning davomiyligiga teng."""
    return str(call_id), outcome


def found(calls, analyses=()):
    hit = ts.find_talk(calls, dict(analyses), T)
    return hit and (hit[0]["duration"], hit[1])


def test_agreed_outcomes_move_even_when_short():
    for outcome in ("material_yuborish", "uchrashuv_kelishildi", "kp_yuborish", "tolov_kelishildi"):
        assert found([talk(80)], [analysis(80, outcome)]) == (80, True)


def test_busy_callback_stays_but_long_talk_moves():
    assert found([talk(60)], [analysis(60, "qayta_qongiroq")]) is None
    assert found([talk(119)], [analysis(119, "oylab_koradi")]) is None
    assert found([talk(160)], [analysis(160, "qayta_qongiroq")]) == (160, True)


def test_refusal_blocks_older_talk_and_unknown_falls_back():
    old, new = talk(300, ago=5 * DAY), talk(40, ago=DAY)
    good = analysis(300, "material_yuborish")
    assert found([old, new], [good, analysis(40, "rad_etdi")]) is None
    assert found([old, new], [good, analysis(40, "aniqlanmadi")]) == (300, True)


def test_without_analysis_waits_a_day_and_needs_three_minutes():
    assert found([talk(200)]) == (200, False)
    assert found([talk(150)]) is None
    assert found([talk(200, ago=HOUR)]) is None
    assert found([talk(200, answered=0)]) is None
    # Yangi uzun suhbat hali tahlil qilinmagan: eski dalil bilan ham shoshilmaydi.
    assert found([talk(200, ago=HOUR), talk(300)], [analysis(300, "material_yuborish")]) is None


class Amo:
    def __init__(self, leads, events=(), fresh=None, patch_code=200):
        self.headers, self.patches, self.posts = {}, [], []
        self.leads, self.events, self.fresh, self.patch_code = leads, list(events), fresh, patch_code

    def get(self, url, params, timeout):
        key = url.rsplit("/", 1)[-1]
        by_id = any(k == "filter[id][]" for k, _ in params)
        rows = {"contacts": [contact(50, PHONE)], "events": self.events,
                "leads": self.fresh if by_id and self.fresh is not None else self.leads}[key]
        return Resp(200, {"_embedded": {key: rows}}) if rows else Resp(204)

    def patch(self, url, json, timeout):
        self.patches.append((url, json))
        return Resp(self.patch_code)

    def post(self, url, json, timeout):
        self.posts.append((url, json))
        return Resp()


def run(amo, mode="live"):
    return ts.run_talk_stage([talk(200)], dict([analysis(200, "qayta_qongiroq")]), T, token="tok", session=amo,
                             base="https://x", mode=mode)


def stuck(lid=1):
    return lead(lid, status=STATUS_ALOQA)


def moved_back(ago):
    def st(sid):
        return [{"lead_status": {"id": sid}}]
    return {"entity_id": 1, "created_at": T - ago, "value_before": st(STATUS_KVALIFIKATSIYA), "value_after": st(STATUS_ALOQA)}


def test_live_moves_and_writes_note():
    amo = Amo([stuck()])
    items = run(amo)
    assert [(i.lead_id, i.applied) for i in items] == [(1, True)]
    assert amo.patches == [("https://x/api/v4/leads/1", {"pipeline_id": 11162698, "status_id": STATUS_KVALIFIKATSIYA})]
    assert amo.posts[0][1][0]["params"]["text"].startswith(ts.NOTE_PREFIX)


def test_report_and_off_do_not_write():
    amo = Amo([stuck()])
    assert len(run(amo, "report")) == 1 and run(amo, "off") == []
    assert amo.patches == amo.posts == []


def test_seller_return_after_talk_is_respected():
    assert run(Amo([stuck()], events=[moved_back(DAY)])) == []
    assert len(run(Amo([stuck()], events=[moved_back(4 * DAY)]))) == 1


def test_lead_already_moved_quiet_and_errors():
    raced = Amo([stuck()], fresh=[lead(1, status=STATUS_KVALIFIKATSIYA)])
    assert run(raced) == [] and raced.patches == []
    quiet = stuck()
    quiet["_embedded"]["tags"] = [{"name": "Tinch qoʻyilsin"}]
    assert run(Amo([quiet])) == []
    assert run(Amo([stuck()], patch_code=500))[0].failed

    class Broken(Amo):
        def get(self, url, params, timeout):
            return Resp(500)

    assert run(Broken([])) is None


def test_report_lines():
    from scripts.hourly_sales_control import talk_lines

    move = ts.TalkMove(1, "A <B>", T, 200, False, applied=True)
    text = "\n".join(talk_lines([move]))
    assert "A &lt;B&gt;" in text and "tahlil yoʻq" in text and "✅" in text
    pending = "\n".join(talk_lines([ts.TalkMove(1, "A", T, 200, True), ts.TalkMove(2, "B", T, 200, True, failed=True)]))
    assert "oʻtkazilmadi" in pending and "boʻlmadi" in pending and "Oʻtkazildi" not in pending and "oʻtdi" not in pending
    assert talk_lines([]) == [] and "tekshirilmagan" in talk_lines(None)[1]


def test_load_outcomes_reads_real_sqlite(tmp_path, monkeypatch):
    from src.database_pool import db_pool

    path = tmp_path / "main.sqlite"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE call_analyses (id INTEGER PRIMARY KEY, call_id TEXT, outcome TEXT)")
    con.executemany("INSERT INTO call_analyses VALUES (?, ?, ?)", [
        (1, "77", "qayta_qongiroq"), (2, "77", "rad_etdi"), (3, "78", None), (4, None, "rad_etdi")])
    con.commit()
    con.close()
    monkeypatch.setattr(db_pool, "local_path", path)
    assert asyncio.run(ts.load_outcomes()) == {"77": "rad_etdi", "78": ""}


def test_similar_duration_does_not_borrow_other_calls_analysis():
    refused, agreed = talk(200, ago=DAY), talk(201, ago=5 * DAY)
    assert found([refused, agreed], [analysis(200, "rad_etdi"), analysis(201, "material_yuborish")]) is None
    assert found([talk(200, ago=HOUR)], [analysis(201, "material_yuborish")]) is None


def test_talk_before_deal_was_created_is_ignored():
    assert run(Amo([lead(1, status=STATUS_ALOQA, created=T - HOUR)])) == []
    assert len(run(Amo([lead(1, status=STATUS_ALOQA, created=T - 2 * DAY + 600)]))) == 1


def test_phone_only_privacy_exclusion_blocks_move(tmp_path, monkeypatch):
    policy = tmp_path / "privacy.json"
    policy.write_text(json.dumps({"phones": [f"+{PHONE}"]}), encoding="utf-8")
    monkeypatch.setenv("CRM_PRIVACY_EXCLUSIONS_PATH", str(policy))
    amo = Amo([stuck()])
    assert run(amo) == [] and amo.patches == []


def test_talk_moves_reads_two_weeks_in_chunks_and_survives_errors(monkeypatch):
    from datetime import timedelta

    from scripts import hourly_sales_control as hs
    from tests.test_seller_ownership import END

    async def rows():
        return {}

    spans = []
    monkeypatch.setattr(hs, "load_outcomes", rows)
    monkeypatch.setattr(hs, "fetch", lambda a, b: spans.append((a, b)) or [])
    monkeypatch.setattr(hs, "run_talk_stage", lambda calls, outcomes, now, mode: [])
    assert hs.talk_moves(END, "live") == []
    week = int(timedelta(days=7).total_seconds())
    assert spans == [(T - 2 * week, T - week), (T - week, T)]

    tries = []

    def flaky(a, b):
        tries.append(a)
        if len(tries) == 1:
            raise hs.requests.ReadTimeout
        return []

    monkeypatch.setattr(hs, "fetch", flaky)
    assert hs.talk_moves(END, "live") == [] and len(tries) == 3

    def broken(a, b):
        raise hs.requests.ReadTimeout

    monkeypatch.setattr(hs, "fetch", broken)
    assert hs.talk_moves(END, "live") is None and hs.talk_moves(END, "off") == []


# --- Goʻshak koʻtarilgan, lekin suhbat qisqa (egasi, 2026-12-29) ---------------------------

def picked(calls, analyses=()):
    hit = ts.find_pickup(calls, dict(analyses), T)
    return hit and hit["duration"]


def test_any_answered_call_is_a_pickup():
    for outcome in ("qayta_qongiroq", "aniqlanmadi", "rad_etdi"):
        assert picked([talk(40)], [analysis(40, outcome)]) == 40
    assert picked([talk(40)]) == 40  # tahlil bir kunda tushmadi
    assert picked([talk(40, answered=0)]) is None and picked([talk(4)]) is None
    # Eng yangi suhbat tahlili hali kutilmoqda: mazmunli chiqishi mumkin.
    assert picked([talk(40), talk(90, ago=HOUR)], [analysis(40, "qayta_qongiroq")]) is None


def run_short(amo, mode="live"):
    return ts.run_talk_stage([talk(48)], {"48": "qayta_qongiroq"}, T, token="tok", session=amo, base="https://x", mode=mode)


def shared_db(tmp_path, monkeypatch):
    from src.database_pool import db_pool

    path = tmp_path / "main.sqlite"
    sqlite3.connect(path).close()
    monkeypatch.setattr(db_pool, "local_path", path)


def test_short_pickup_moves_and_is_remembered(tmp_path, monkeypatch):
    shared_db(tmp_path, monkeypatch)
    monkeypatch.setattr(ts.time, "time", lambda: T)
    amo = Amo([stuck()])
    item, = run_short(amo)
    assert item.applied and not item.meaningful
    assert amo.patches[0][1]["status_id"] == STATUS_KVALIFIKATSIYA
    assert "asos: telefonni koʻtargan" in amo.posts[0][1][0]["params"]["text"]
    assert asyncio.run(ts.moved_on_pickup(1, T + 20)) is True
    assert asyncio.run(ts.moved_on_pickup(1, T + DAY)) is False  # keyin sotuvchi oʻzi oʻtkazgan
    assert asyncio.run(ts.moved_on_pickup(2, T)) is False


def test_meaningful_move_is_not_marked_as_pickup(tmp_path, monkeypatch):
    shared_db(tmp_path, monkeypatch)
    item, = run(Amo([stuck()]))
    assert item.meaningful and asyncio.run(ts.moved_on_pickup(1, int(ts.time.time()))) is False


def test_pickup_is_not_moved_when_it_cannot_be_remembered(monkeypatch):
    async def broken(*_):
        raise sqlite3.OperationalError

    monkeypatch.setattr(ts, "remember_pickup", broken)
    amo = Amo([stuck()])
    assert run_short(amo)[0].failed and amo.patches == []


def test_seller_return_after_short_pickup_is_respected():
    assert run_short(Amo([stuck()], events=[moved_back(DAY)]), "report") == []


def test_report_line_names_short_pickup():
    from scripts.hourly_sales_control import talk_lines

    assert "suhbat, telefonni koʻtargan." in talk_lines([ts.TalkMove(1, "A", T, 48, True, meaningful=False, applied=True)])[1]


def test_rejected_move_forgets_the_pickup_but_unclear_answer_keeps_it(tmp_path, monkeypatch):
    shared_db(tmp_path, monkeypatch)
    monkeypatch.setattr(ts.time, "time", lambda: T)
    assert run_short(Amo([stuck()], patch_code=400))[0].failed
    assert asyncio.run(ts.moved_on_pickup(1, T + 120)) is False
    assert run_short(Amo([stuck()], patch_code=504))[0].failed  # amoCRM oʻtkazgan boʻlishi mumkin
    assert asyncio.run(ts.moved_on_pickup(1, T + 120)) is True


def test_amo_requests_wait_out_the_rate_limit_only():
    from src.services.call_analytics.sales_control import amo_session

    retry = amo_session().get_adapter("https://x").max_retries
    assert all(retry.is_retry(method, 429) for method in ("GET", "PATCH", "POST"))
    # Bajarilgan boʻlishi mumkin: Retry-After sarlavhasi boʻlsa ham qaytarilmaydi.
    assert not any(retry.is_retry("POST", code, has_retry_after=True) for code in (413, 500, 503, 504))
    assert retry.connect == retry.read == 0 and retry.raise_on_status is False


def test_rate_limited_move_is_retried_over_http(tmp_path, monkeypatch):
    """Haqiqiy HTTP: 429 dan keyin PATCH qayta yuboriladi, chegara oʻtmasa javob qaytadi."""
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    from src.services.call_analytics.sales_control import amo_session

    codes, seen = [429, 200, 429, 429, 429, 429, 429], []

    class Handler(BaseHTTPRequestHandler):
        def do_PATCH(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            seen.append(codes[len(seen)])
            self.send_response(seen[-1])
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *_):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        monkeypatch.setattr("urllib3.util.retry.time.sleep", lambda _: None)
        session = amo_session()
        session.mount("http://", session.get_adapter("https://x"))
        url = f"http://127.0.0.1:{server.server_port}/"
        assert session.patch(url, json={}, timeout=5).status_code == 200 and seen == [429, 200]
        assert session.patch(url, json={}, timeout=5).status_code == 429 and len(seen) == 7
    finally:
        server.shutdown()
        server.server_close()
