from src.services.call_analytics import sales_control as sc
from src.services.call_analytics import stale_leads as st
from tests.test_seller_ownership import DAY, DISPLAY, Resp, T, lead, touch


def ev(lid, ts, kind="outgoing_call"):
    return {**touch(ts, kind), "entity_id": lid}


def note(lid, ts, prefix):
    return {"entity_id": lid, "created_at": ts, "params": {"text": f"{prefix}: x"}}


def test_plan_remind_offer_wait_and_skip():
    leads = [
        lead(1, "Sigmon"),                          # jim -> eslatma
        lead(2, "Sigmon"),                          # yaqinda qoʻngʻiroq -> tegilmaydi
        lead(3, "Tetamura"),                        # eslatilgan, 1 kun oʻtdi -> kim oladi
        lead(4, "Tetamura"),                        # eslatilgan, 2 soat oldin -> kutadi
        lead(5, "Tetamura"),                        # avval guruhga tashlangan
        lead(6, None),                              # sotuvchisiz -> tegilmaydi
        lead(7, "Sigmon", created=T - 3 * DAY),     # yangi lid
        lead(8, "Sigmon", status=143),              # yopilgan
    ]
    events = [ev(2, T - 2 * DAY), ev(1, T - 2 * DAY, "outgoing_chat_message") | {"created_by": sc.BOT_USER_ID}]
    notes = [note(3, T - DAY, st.REMIND_PREFIX), note(4, T - 7200, st.REMIND_PREFIX),
             note(5, T - 2 * DAY, st.REMIND_PREFIX), note(5, T - DAY, st.OFFER_PREFIX)]
    p = st.plan(leads, events, notes, T)
    assert p.remind == {"sigmona": [(1, "L1")]}
    assert p.offer == [(3, "L3", "tetamura")]
    assert (p.waiting, p.offered_before) == (1, 1)


def test_plan_daily_limit_and_old_notes_restart():
    leads = [lead(i, "Sigmon") for i in range(1, 5)]
    p = st.plan(leads, [], [note(1, T - 20 * DAY, st.OFFER_PREFIX)], T, limit=2)
    assert len(p.remind["sigmona"]) == 2 and p.backlog == {"sigmona": 2}


class Amo:
    def __init__(self, leads, events=(), notes=(), post_code=200):
        self.headers, self.posts = {}, []
        self.data = {"leads": list(leads), "events": list(events), "notes": list(notes), "tasks": []}
        self.post_code = post_code

    def get(self, url, params, timeout):
        key = "notes" if url.endswith("/notes") else url.rsplit("/", 1)[-1]
        rows = self.data[key]
        return Resp(200, {"_embedded": {key: rows}}) if rows else Resp(204)

    def post(self, url, json, timeout):
        self.posts.append((url, json))
        return Resp(self.post_code)


def run(amo, mode="live"):
    return st.run_stale(T, display=DISPLAY, token="tok", session=amo, base="https://x", mode=mode,
                        publish=lambda batch: None)


def test_run_writes_notes_in_live_only():
    amo = Amo([lead(1, "Sigmon"), lead(3, "Tetamura")], notes=[note(3, T - DAY, st.REMIND_PREFIX)])
    p = run(amo)
    assert p.applied and [u for u, _ in amo.posts] == ["https://x/api/v4/leads/1/notes", "https://x/api/v4/leads/3/notes"]
    texts = [b[0]["params"]["text"] for _, b in amo.posts]
    assert texts[0].startswith(st.REMIND_PREFIX) and "Sigmonga" in texts[0]
    assert texts[1].startswith(st.OFFER_PREFIX)
    rep = Amo([lead(1, "Sigmon")])
    assert not run(rep, mode="report").applied and rep.posts == []
    assert run(rep, mode="off") is None


def test_run_failures_do_not_raise():
    class Broken(Amo):
        def get(self, url, params, timeout):
            return Resp(500)

    assert run(Broken([])) is None
    bad = Amo([lead(1, "Sigmon")], post_code=500)
    p = run(bad)
    assert p.remind and not p.applied


def test_messages():
    from scripts.hourly_sales_control import stale_messages

    p = st.StalePlan(remind={"sigmona": [(1, "Mijoz <A>")]}, offer=[(3, "L3", "tetamura")],
                     backlog={"sigmona": 4}, applied=True)
    msgs = stale_messages(p, DISPLAY)
    assert len(msgs) == 2
    assert "Mijoz &lt;A&gt;" in msgs[0] and "Yana 4 ta" in msgs[0] and "leads/detail/1" in msgs[0]
    assert "Kim oladi?" in msgs[1] and "avval Tetamura" in msgs[1] and "izohi yozilmadi" not in msgs[1]
    assert stale_messages(None, DISPLAY) == []
    assert stale_messages(st.StalePlan(), DISPLAY) == []
