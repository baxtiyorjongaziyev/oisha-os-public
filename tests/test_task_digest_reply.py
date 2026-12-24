import asyncio
import json
from datetime import datetime
from types import SimpleNamespace

from src.handlers import task_digest_reply as h
from src.services.core.crm.task_notifier import reply_followup as rf

ITEMS = [
    {"task_id": 1, "lead_id": 100, "lead_name": "Temur aka kofe", "task_text": "qo'ng'iroq"},
    {"task_id": 2, "lead_id": 200, "lead_name": "Nasiba Testova", "task_text": "a"},
    {"task_id": 3, "lead_id": 200, "lead_name": "Nasiba Testova", "task_text": "b"},
    {"task_id": 4, "lead_id": 300, "lead_name": "Akbarali", "task_text": "c"},
]
NOW = datetime(2026, 12, 14, 11, 0)


class FakeCRM:
    def __init__(self):
        self.notes, self.tasks = [], []

    async def add_lead_note_async(self, lead_id, text):
        self.notes.append((lead_id, text))
        return True

    async def update_task_async(self, task_id, **kw):
        self.tasks.append((task_id, kw))
        return True


class FakeDB:
    def __init__(self):
        self.s = {}

    async def get_state(self, k):
        return self.s.get(k)

    async def set_state(self, k, v):
        self.s[k] = v


class FakeRouter:
    def __init__(self, rows):
        self.rows = rows

    async def generate_text(self, prompt, **kw):
        return SimpleNamespace(text="Natija:\n" + json.dumps(self.rows))


ROWS = [
    {"lead_id": 100, "outcome": "rejected", "note": "fikri oʻzgarmadi", "line": "Temur aka"},
    {"lead_id": 200, "outcome": "no_answer", "note": "koʻtarmayapti", "line": "Nasiba"},
    {"lead_id": 999, "outcome": "later", "note": "x", "line": "Gulzoda opa mebel"},
]


def test_parse_outcomes_drops_unknown_leads():
    outcomes, unmatched = rf.parse_outcomes(json.dumps(ROWS), ITEMS)
    assert [o["lead_id"] for o in outcomes] == [100, 200]
    assert unmatched == ["Gulzoda opa mebel"]
    assert rf.parse_outcomes("bu json emas", ITEMS) == ([], [])


def test_due_date_given_and_default():
    later = rf._due_ts({"outcome": "later", "due_date": "2027-01-05"}, NOW)
    assert datetime.fromtimestamp(later) == datetime(2027, 1, 5, 10, 0)
    default = rf._due_ts({"outcome": "no_answer", "due_date": None}, NOW)
    assert datetime.fromtimestamp(default) == datetime(2026, 12, 15, 10, 0)


def test_apply_outcomes_closes_duplicates_and_never_changes_stage():
    crm = FakeCRM()
    outcomes, _ = rf.parse_outcomes(json.dumps(ROWS), ITEMS)
    report = asyncio.run(rf.apply_outcomes(crm, outcomes, ITEMS, "Omeganzerin", NOW))
    assert report["to_close"] == ["Temur aka kofe"]
    assert report["updated"] == ["Nasiba Testova"]
    by_task = dict(crm.tasks)
    assert by_task[1]["is_completed"] is True
    assert "complete_till" in by_task[2]
    assert by_task[3]["is_completed"] is True  # takror vazifa yopiladi
    assert 4 not in by_task
    assert len(crm.notes) == 2 and "Omeganzerin" in crm.notes[0][1]
    assert rf.missing_leads(ITEMS, outcomes) == ["Akbarali"]


def _msg(text, reply_mid=55):
    replies = []

    async def reply(t, **kw):
        replies.append(t)

    m = SimpleNamespace(
        text=text, caption=None, chat=SimpleNamespace(id=-1),
        reply_to_message=SimpleNamespace(message_id=reply_mid),
        from_user=SimpleNamespace(id=7, is_bot=False, username="mm", first_name="Omeganzerin"),
        reply=reply,
    )
    return m, replies


def test_handler_applies_once_per_lead():
    db, crm = FakeDB(), FakeCRM()
    asyncio.run(rf.remember_digest(db, -1, 55, "omeganzerin", ITEMS))
    m, replies = _msg("- Temur aka yoʻq dedi\n- Nasiba koʻtarmayapti")
    code = asyncio.run(h.handle_digest_reply(m, db=db, amocrm=crm, is_admin=lambda uid: True, router=FakeRouter(ROWS)))
    assert code == "applied"
    assert "Gulzoda" in replies[0] and "Akbarali" in replies[0]
    assert db.s[rf.state_key(-1, 55)]["done_leads"] == [100, 200]
    n = len(crm.tasks)
    asyncio.run(h.handle_digest_reply(m, db=db, amocrm=crm, is_admin=lambda uid: True, router=FakeRouter(ROWS)))
    assert len(crm.tasks) == n  # qayta ishlangan lidlar LLM'ga ham bormaydi


def test_handler_ignores_unknown_message_and_outsiders():
    db = FakeDB()
    m, _ = _msg("salom", reply_mid=1)
    assert asyncio.run(h.handle_digest_reply(m, db=db, amocrm=FakeCRM(), is_admin=lambda uid: True)) == "ignored"
    asyncio.run(rf.remember_digest(db, -1, 55, "x", ITEMS))
    m, _ = _msg("salom")
    m.from_user = SimpleNamespace(id=9, is_bot=True)
    assert asyncio.run(h.handle_digest_reply(m, db=db, amocrm=FakeCRM(), is_admin=lambda uid: False)) == "not_staff"
