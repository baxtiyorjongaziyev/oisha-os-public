import pytest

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
    p = st.plan(leads, events, notes, T, calls={2: [T - 2 * DAY]})
    assert p.remind == {"sigmona": [(1, "L1")]}
    assert p.offer == [(3, "L3", "tetamura")]
    assert (p.waiting, p.offered_before) == (1, 1)


def test_plan_daily_limit_and_old_notes_restart():
    leads = [lead(i, "Sigmon") for i in range(1, 5)]
    p = st.plan(leads, [], [note(1, T - 20 * DAY, st.OFFER_PREFIX)], T, limit=2)
    assert len(p.remind["sigmona"]) == 2 and p.backlog == {"sigmona": 2}


def test_only_call_notes_and_human_messages_establish_contact():
    events = [ev(1, T - DAY), ev(2, T - DAY, "incoming_call"), ev(3, T - DAY, "outgoing_chat_message")]
    p = st.plan([lead(i, "Sigmon") for i in range(1, 5)], events, [], T, calls={4: [T - DAY]})
    assert p.remind == {"sigmona": [(1, "L1"), (2, "L2")]}


@pytest.mark.parametrize("text", [
    "⚠️ Stagnatsiya! Bogʻlaning yoki yoping.",
    "📞 [Staff] Mijozning telefon raqamini aniqlashtirib kontaktga kiriting (bitim #1)",
    "📵 Javobsiz qoʻngʻiroq — qayta qoʻngʻiroq qiling",
    "🎯 VAZIFA: qoʻngʻiroq qilish",
    "🤖 Oisha-OS Keyingi Qadam: aloqa",
    "Telefon raqamini toping",
])
def test_nonzero_creator_alone_does_not_verify_callback(text):
    crm = Amo([lead(1, "Sigmon")])
    crm.data["tasks"] = [dict(entity_type="leads", entity_id=1, is_completed=False, task_type_id=1,
                              created_by=10, responsible_user_id=10, complete_till=T + DAY, text=text)]
    assert run(crm, mode="report").remind == {"sigmona": [(1, "L1")]}
    crm.data["tasks"][0]["text"] = "Dushanbaga aloqa"
    assert not run(crm, mode="report").remind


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


def _delivery(crm, journal, publish):
    return st.run_stale(T, token="tok", session=crm, base="https://x", mode="live",
                        publish=publish, journal=journal)


def test_marker_recovery_does_not_resend_and_ignores_unrelated_leads(tmp_path):
    journal = tmp_path / "receipts.sqlite"
    crm = Amo([lead(1, "Sigmon")], post_code=500)
    sent = []
    push = lambda b: sent.extend(lid for lid, _ in b.remind["sigmona"])
    assert not _delivery(crm, journal, push).applied
    crm.post_code = 200
    crm.data["leads"].append(lead(2, "Sigmon"))
    assert _delivery(crm, journal, push).applied
    _delivery(crm, journal, push)
    assert sent == [1, 2]
    assert [u.split("/")[-2] for u, _ in crm.posts] == ["1", "1", "2"]


def test_overlap_and_ambiguous_failure_never_replay_in_the_same_day(tmp_path):
    journal = tmp_path / "receipts.sqlite"
    crm = Amo([lead(1, "Sigmon")])
    sent = []

    def send(batch):
        sent.append(batch)
        _delivery(crm, journal, sent.append)
        raise RuntimeError("delivery unknown")

    with pytest.raises(RuntimeError, match="delivery unknown"):
        _delivery(crm, journal, send)
    _delivery(crm, journal, sent.append)
    assert len(sent) == 1 and not crm.posts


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
