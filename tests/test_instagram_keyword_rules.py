"""Kalit soʻz qoidalari: xabar yoʻqolmaydi, takror ketmaydi, holat Meta javobidan olinadi."""
import asyncio
import hashlib
import hmac
import json
import sqlite3
import time

import pytest
import requests
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api.routes import instagram_routes, instagram_rules
from src.services.core.instagram import api_helpers, follow_gate, keyword_queue as queue, keyword_store as store
from src.services.core.instagram import webhook_processor

OWN = "own"


class Reply:
    def __init__(self, status=200, body=None):
        self.status_code, self._body = status, body

    def json(self):
        if self._body is None:
            raise ValueError
        return self._body


def error(code, status=400, **extra):
    return Reply(status, {"error": {"code": code, "message": f"xato {code}", **extra}})


class Meta:
    written = None  # izohning Metaʼdagi vaqti

    def get(self, url, **kwargs):
        if isinstance(self.written, Reply):
            return self.written
        stamp = time.gmtime(later(5) if self.written is None else self.written)
        return Reply(200, {"timestamp": time.strftime("%Y-%m-%dT%H:%M:%S+0000", stamp)})

    def __init__(self):
        self.sent, self.answers, self.acks, self.alerts = [], [], [], []

    def post(self, url, json=None, **kwargs):
        self.sent.append(json)
        answer = self.answers.pop(0) if self.answers else Reply(200, {"message_id": f"mid{len(self.sent)}"})
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.fixture
def meta(tmp_path, monkeypatch):
    monkeypatch.setenv("OISHA_IG_FLOW_DB_PATH", str(tmp_path / "flows.db"))
    monkeypatch.setenv("META_APP_ID", "77")
    monkeypatch.setenv("CRM_PRIVACY_EXCLUSIONS_PATH", str(tmp_path / "private.json"))
    (tmp_path / "private.json").write_text(json.dumps({"usernames": ["yaqin"]}), encoding="utf-8")
    fake = Meta()
    monkeypatch.setattr(queue.requests, "post", fake.post)
    monkeypatch.setattr(queue.requests, "get", fake.get)
    monkeypatch.setattr(webhook_processor, "_get_meta_credentials", lambda: ("tok", OWN))
    monkeypatch.setattr(api_helpers, "reply_to_comment", lambda c, t, tok: fake.acks.append((c, t)) or True)

    async def alert(text):
        fake.alerts.append(text)
        return True

    monkeypatch.setattr(queue, "_alert", alert)
    monkeypatch.setattr(queue, "_alert_at", 0.0)
    return fake


def rule(**extra):
    saved = store.save_rule({"keywords": "start, старт", "text": "Javob matni", "active": True, **extra})
    return saved


def later(seconds):
    return time.time() + seconds


def comment(cid="c1", text="START", person="u1", name="ali", at=None):
    return queue.comment(cid, text, person, name, later(1) if at is None else at)


def dm(mid="m1", text="start", person="u1", **message):
    return {"entry": [{"id": OWN, "messaging": [{"sender": {"id": person}, "recipient": {"id": OWN},
            "timestamp": int(later(1) * 1000), "message": {"mid": mid, "text": text, **message}}]}]}


def echo(mid, person="u1", text="Javob matni", **message):
    return {"entry": [{"id": OWN, "messaging": [{"sender": {"id": OWN}, "recipient": {"id": person},
            "message": {"mid": mid, "text": text, "is_echo": True, **message}}]}]}


def work(times=1):
    async def go():
        return [await queue.run_once() for _ in range(times)]
    return asyncio.run(go())


def states():
    return [row["state"] for row in reversed(store.status()["events"])]


def due():
    with store._db() as db:
        db.execute("UPDATE ig_rule_events SET next_at=0")
        db.execute("DELETE FROM ig_rule_pause")


# --- qoida ---

def test_rule_is_off_until_switched_on(meta):
    saved = store.save_rule({"keywords": "Start", "text": "x"})
    assert saved["active"] is False and not comment()
    saved = store.save_rule({"active": True}, saved["id"])
    assert saved["keywords"] == ["start"] and saved["text"] == "x"  # qolgan maydonlar joyida
    assert comment()


@pytest.mark.parametrize("bad", [
    {"keywords": ""}, {"text": " "}, {"text": "ў" * 501}, {"match": "boshqa"}, {"active": "false"},
    {"on_comment": False, "on_direct": False}, {"until": "31.12.2026"}, {"public_ack": "a" * 301},
    {"keywords": "a" * 41}, {"keywords": [str(n) for n in range(21)]},
])
def test_bad_rule_is_refused(meta, bad):
    with pytest.raises(ValueError):
        store.save_rule({"keywords": "start", "text": "x", **bad})


def test_two_live_rules_cannot_share_a_word(meta):
    rule(on_direct=False)
    with pytest.raises(ValueError):
        rule()
    rule(on_comment=False)  # boshqa kanalda mumkin


def test_words(meta):
    rule()
    for text in ("START", " start! ", "Старт", "«START» 🔥"):
        assert comment(cid=text, person=text, text=text), text
    for text in ("startap", "qachon start?", "@start", "#start", ""):
        assert not comment(cid=f"x{text}", text=text), text


def test_contains_and_exact_wins(meta):
    wide = rule(keywords="narx", match="contains")
    exact = rule(keywords="narx ber")
    assert comment(cid="a", text="Logo narx qancha") and comment(cid="b", text="narx ber", person="u2")
    assert not comment(cid="c", text="narxlar")
    assert [row["rule_id"] for row in reversed(store.status()["events"])] == [wide["id"], exact["id"]]


def test_until_is_the_whole_day_in_tashkent(meta):
    assert store.save_rule({"keywords": "a", "text": "x", "until": "2026-12-31"})["until"] == 1798743600
    rule(until=time.time() - 1)
    assert not comment()


def test_old_comments_get_nothing_when_a_rule_is_switched_on(meta):
    saved = rule()
    assert not comment(cid="old", at=time.time() - 3600)
    store.save_rule({"active": False}, saved["id"])
    before = time.time()
    time.sleep(0.02)
    store.save_rule({"active": True}, saved["id"])
    assert not comment(cid="oraliq", at=before)
    since = store.list_rules()[0]["since"]
    store.save_rule({"text": "Yangi matn"}, saved["id"])
    assert store.list_rules()[0]["since"] == since  # matn oʻzgarsa, kutayotganlar yoʻqolmaydi


# --- yuborish va takror ---

def test_comment_gets_one_direct_and_one_public_reply(meta):
    rule(public_ack="Directʼga yozdim.")
    assert comment() and comment()  # Meta va skaner bitta izohni ikki marta koʻradi
    work(3)
    assert meta.sent == [{"recipient": {"comment_id": "c1"}, "message": {"text": "Javob matni"}}]
    assert meta.acks == [("c1", "Directʼga yozdim.")] and states() == ["yuborildi"] and not meta.alerts


def test_one_person_once(meta):
    rule()
    assert comment() and comment(cid="c2")
    queue.absorb(dm())
    work(3)
    assert len(meta.sent) == 1 and states() == ["yuborildi", "takror", "takror"]


def test_every_time_when_once_is_off(meta):
    rule(once=False)
    comment(), comment(cid="c2")
    work(2)
    assert len(meta.sent) == 2


def test_private_person_is_left_alone(meta):
    rule()
    assert not comment(name="yaqin")


def test_switched_off_rule_cancels_the_queue(meta):
    saved = rule()
    comment()
    store.save_rule({"active": False}, saved["id"])
    work()
    assert meta.sent == [] and states() == ["bekor"]


# --- Meta xatolari ---

def test_temporary_error_is_retried_and_nothing_is_lost(meta):
    rule()
    comment()
    meta.answers = [error(2, 500), requests.ConnectTimeout(), Reply(200, {"message_id": "ok"})]
    for _ in range(3):
        work()
        due()
    assert len(meta.sent) == 3 and states() == ["yuborildi"] and not meta.alerts


def test_retry_waits(meta):
    rule()
    comment()
    meta.answers = [error(2, 500)]
    work(3)
    assert len(meta.sent) == 1 and states() == ["navbatda"]


def test_rejection_is_recorded_with_the_reason_and_the_owner_is_told(meta):
    rule()
    comment()
    meta.answers = [error(200, 403, error_subcode=2534048)]
    work(2)
    event = store.status()["events"][0]
    assert event["state"] == "rad_etildi" and "200/2534048" in event["error"]
    assert len(meta.sent) == 1 and len(meta.alerts) == 1 and "ali" in meta.alerts[0]
    assert comment(cid="c2")  # odam qayta yozsa, yana urinib koʻriladi
    work()
    assert states() == ["rad_etildi", "yuborildi"]


def test_alert_that_did_not_go_out_is_repeated(meta, monkeypatch):
    rule()
    comment()
    meta.answers = [error(100)]
    seen = []

    async def broken(text):
        seen.append(text)
        return len(seen) > 1

    monkeypatch.setattr(queue, "_alert", broken)
    for _ in range(3):
        monkeypatch.setattr(queue, "_alert_at", 0.0)
        work()
    assert len(seen) == 2


@pytest.mark.parametrize("answer", [error(613), error(4), error(190, 401), Reply(429, {"error": {"code": 0, "message": ""}})])
def test_limit_or_token_stops_everything_but_keeps_the_queue(meta, answer):
    rule()
    comment(), comment(cid="c2", person="u2")
    meta.answers = [answer]
    work(3)
    assert len(meta.sent) == 1 and states() == ["navbatda", "navbatda"]
    assert store.status()["pause"] and len(meta.alerts) == 1
    due()
    work(2)
    assert states() == ["yuborildi", "yuborildi"]


def test_gives_up_after_six_attempts(meta):
    rule()
    comment()
    meta.answers = [error(2, 500)] * 9
    for _ in range(9):
        work()
        due()
    assert len(meta.sent) == 6 and states() == ["rad_etildi"]


def test_direct_without_an_answer_is_not_sent_twice(meta):
    rule()
    queue.absorb(dm())
    meta.answers = [requests.ReadTimeout()]
    work()
    due()
    work()
    assert len(meta.sent) == 1 and states() == ["nomalum"] and len(meta.alerts) == 1
    queue.absorb(dm("m2"))
    work()
    assert len(meta.sent) == 1  # birinchisi yetib borgan boʻlishi mumkin


def test_comment_without_an_answer_is_retried_and_meta_guards_the_repeat(meta):
    rule()
    comment()
    meta.answers = [requests.ReadTimeout(), error(10900)]
    work()
    due()
    work()
    assert len(meta.sent) == 2 and states() == ["yuborildi"]


def test_success_without_a_message_id_is_not_called_sent(meta):
    rule()
    queue.absorb(dm())
    meta.answers = [Reply(200, {})]
    work()
    assert states() == ["nomalum"]


def test_hourly_limit(meta, monkeypatch):
    monkeypatch.setattr(queue, "PER_HOUR", 1)
    rule()
    comment(), comment(cid="c2", person="u2")
    work(3)
    assert states() == ["yuborildi", "navbatda"]


def test_window_is_over(meta):
    rule()
    comment()
    with store._db() as db:
        db.execute("UPDATE ig_rule_events SET event_at=event_at-?", (7 * 86400,))
    work()
    assert meta.sent == [] and states() == ["muddati_otdi"] and meta.alerts


@pytest.mark.parametrize("channel,state,sends", [("comment", "yuborildi", 1), ("direct", "nomalum", 0)])
def test_server_stopped_in_the_middle(meta, channel, state, sends):
    rule()
    comment() if channel == "comment" else queue.absorb(dm())
    store.claim_next(time.time(), 10)
    work()
    assert states() == ["yuborilmoqda"]
    with store._db() as db:
        db.execute("UPDATE ig_rule_events SET updated_at=0")
    work()
    assert states() == [state] and len(meta.sent) == sends


# --- yetdi, oʻqildi, sotuvchi ---

def test_delivered_and_read_come_only_from_meta(meta):
    rule()
    queue.absorb(dm())
    work()
    assert states() == ["yuborildi"]
    queue.absorb(echo("mid1"))
    assert states() == ["yetdi"]
    queue.absorb({"entry": [{"id": OWN, "messaging": [{"sender": {"id": "u1"}, "read": {"mid": "mid1"}}]}]})
    queue.absorb(echo("mid1"))
    assert states() == ["oqildi"]


def test_echo_that_overtakes_the_answer(meta):
    rule()
    queue.absorb(dm())
    row = store.claim_next(time.time(), 10)
    queue.absorb(echo("fast"))
    store.mark_sent(row["id"], "fast", time.time())
    assert states() == ["yetdi"] and store.status()["events"][0]["sent_at"]


def test_seller_stops_the_automation(meta):
    rule()
    queue.absorb(echo("human", text="Salom, men yozaman"))
    queue.absorb(dm())
    comment(cid="c9", person="u2")
    work(2)
    assert states() == ["sotuvchi", "yuborildi"] and len(meta.sent) == 1


def test_our_own_other_messages_are_not_a_seller(meta):
    rule()
    queue.absorb(echo("auto", text="Boshqa avtojavob", app_id=77))
    queue.absorb(dm())
    work()
    assert states() == ["yuborildi"]


def test_ignored_events(meta):
    rule()
    queue.absorb(dm(person=OWN))
    queue.absorb(dm(is_deleted=True))
    for broken in (None, [], {"entry": None}, {"entry": [None, {"messaging": [None, {"message": "x"}], "changes": [{}]}]}):
        queue.absorb(broken)
    own = {"entry": [{"id": OWN, "changes": [{"field": "comments", "value": {"id": "c", "text": "start", "from": {"id": OWN}}}]}]}
    queue.absorb(own)
    assert states() == []


def test_standby_is_taken_too(meta):
    rule()
    payload = dm()
    payload["entry"][0]["standby"] = payload["entry"][0].pop("messaging")
    queue.absorb(payload)
    assert states() == ["navbatda"]


# --- mustaqil tekshiruvda topilganlar ---

def change(cid="c1", person="u1", text="START"):
    return {"entry": [{"id": OWN, "time": int(later(9)), "changes": [{"field": "comments", "value": {
        "id": cid, "text": text, "from": {"id": person, "username": "ali"}}}]}]}


def test_echo_during_the_wait_stops_the_second_copy(meta):
    rule()
    queue.absorb(dm())
    meta.answers = [error(2, 500)]
    work()
    queue.absorb(echo("real"))
    due()
    work()
    assert len(meta.sent) == 1 and states() == ["yetdi"]


@pytest.mark.parametrize("stop", ["seller", "off"])
def test_maybe_delivered_is_never_repeated(meta, stop):
    saved = rule()
    comment()
    meta.answers = [requests.ReadTimeout()]
    work()
    if stop == "seller":
        queue.absorb(echo("human", text="Salom"))
    else:
        store.save_rule({"active": False}, saved["id"])
    due()
    work()
    assert states() == ["nomalum"] and len(meta.alerts) == 1
    with store._db() as db:
        db.execute("DELETE FROM ig_rule_people")
    store.save_rule({"active": True}, saved["id"])
    comment(cid="c2")
    work()
    assert len(meta.sent) == 1


def test_late_webhook_of_an_old_comment_gets_nothing(meta):
    rule()
    meta.written = time.time() - 600
    queue.absorb(change())
    work()
    assert meta.sent == [] and states() == ["bekor"] and not meta.alerts


def test_new_comment_from_the_webhook_is_answered(meta):
    rule()
    queue.absorb(change())
    work()
    assert len(meta.sent) == 1 and states() == ["yuborildi"]


def test_comment_time_unavailable_means_wait(meta):
    rule()
    meta.written = error(2, 500)
    queue.absorb(change())
    work()
    assert meta.sent == [] and states() == ["navbatda"]
    meta.written = None
    due()
    work()
    assert states() == ["yuborildi"]


def test_deleted_comment_is_rejected(meta):
    rule()
    meta.written = error(100)
    queue.absorb(change())
    work()
    assert meta.sent == [] and states() == ["rad_etildi"]


def test_new_question_after_the_answer_is_not_swallowed(meta):
    rule(keywords="narx", match="contains")
    assert comment(text="narx qancha")
    work()
    assert not comment(cid="c2", text="narx 2 ta logo uchun boshqachami")
    assert comment(cid="c3", text="narx")


def test_repeat_takes_over_when_the_first_one_fails(meta):
    rule()
    comment(), comment(cid="c2")
    meta.answers = [error(100)]
    work(2)
    assert states() == ["rad_etildi", "yuborildi"]


def test_person_who_wrote_in_time_is_answered_after_the_deadline(meta):
    saved = rule()
    comment(at=time.time() + 0.01)
    time.sleep(0.05)
    store.save_rule({"until": time.time()}, saved["id"])
    work()
    assert states() == ["yuborildi"]


def test_direct_in_the_changes_format(meta):
    rule()
    value = dm()["entry"][0]["messaging"][0]
    queue.absorb({"entry": [{"id": OWN, "changes": [{"field": "messages", "value": value}]}]})
    assert states() == ["navbatda"]


def test_one_broken_event_does_not_lose_the_others(meta, monkeypatch):
    rule()
    real = store.capture

    def capture(channel, event_id, *args, **kwargs):
        if event_id == "bad":
            raise TypeError
        return real(channel, event_id, *args, **kwargs)

    monkeypatch.setattr(store, "capture", capture)
    payload = dm("bad")
    payload["entry"] += dm("good")["entry"]
    queue.absorb(payload)
    assert states() == ["navbatda"]


def test_too_old_event_is_not_captured(meta):
    rule()
    assert not comment(at=time.time() - 8 * 86400)


# --- webhook, skaner, API ---

def test_scanner_leaves_the_comment_to_the_rule(meta):
    rule()
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S+0000", time.gmtime(later(5)))
    kwargs = dict(comment_id="c1", comment_text="START", commenter_id="u1", commenter_name="ali", access_token="tok")
    assert asyncio.run(follow_gate.try_comment(None, timestamp=stamp, **kwargs)) == "held"
    assert asyncio.run(follow_gate.try_comment(None, **kwargs)) == "held"
    kwargs.update(comment_id="c2", comment_text="Zoʻr")
    assert asyncio.run(follow_gate.try_comment(None, timestamp=stamp, **kwargs)) is None
    assert states() == ["navbatda"]


@pytest.fixture
def client(meta, monkeypatch):
    app = FastAPI()
    app.include_router(instagram_routes.router)
    processed = []

    async def process(body):
        processed.append(body)

    from src.services.core import instagram_agent
    monkeypatch.setattr(instagram_agent, "process_instagram_webhook", process)
    monkeypatch.setattr(instagram_agent, "verify_signature", lambda raw, sign: webhook_verify(raw, sign))
    web = TestClient(app)
    web.processed = processed
    return web


def webhook_verify(raw, sign):
    from src.services.core.instagram.webhook_verifier import verify_signature
    return verify_signature(raw, sign, app_secret="sir")


def post(client, payload, secret="sir"):
    raw = json.dumps(payload).encode()
    sign = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return client.post("/api/instagram/webhook", content=raw, headers={"X-Hub-Signature-256": sign}).status_code


def test_webhook_checks_the_signature_and_stores_before_answering(client):
    rule()
    assert post(client, dm(), secret="boshqa") == 403 and states() == []
    assert client.post("/api/instagram/webhook", json=dm()).status_code == 403
    assert post(client, dm()) == 200 and post(client, dm()) == 200
    assert states() == ["navbatda"]


def test_meta_is_asked_to_repeat_when_the_event_was_not_stored(client, monkeypatch):
    def broken(payload):
        raise sqlite3.OperationalError("disk full")

    monkeypatch.setattr(queue, "absorb", broken)
    assert post(client, dm()) == 503 and client.processed == []


def test_direct_with_a_rule_gets_no_ai_answer(meta, monkeypatch):
    from src.services.core.instagram import dm_manager
    rule()
    queue.absorb(dm())

    async def never(*args):
        raise AssertionError("AI chaqirilmasin")

    monkeypatch.setattr(dm_manager, "handle_dm", never)
    monkeypatch.setattr(webhook_processor, "_record_chat_manager", lambda *a: None)
    asyncio.run(webhook_processor._process_dm("u1", "start", "", None, "m1"))


def test_api(meta, monkeypatch):
    app = FastAPI()
    app.include_router(instagram_rules.router)
    assert TestClient(app).get("/api/chat/instagram-rules").status_code in (401, 403)
    for route in instagram_rules.router.routes:
        for need in getattr(getattr(route, "dependant", None), "dependencies", []):
            app.dependency_overrides[need.call] = lambda: None
    web = TestClient(app)
    base = "/api/chat/instagram-rules"
    assert web.post(base, json={"keywords": "start"}).status_code == 422
    made = web.post(base, json={"keywords": "start", "text": "x"}).json()["rule"]
    assert web.put(f"{base}/{made['id']}", json={"active": True}).json()["rule"]["active"] is True
    monkeypatch.delenv("META_APP_ID")
    assert web.put(f"{base}/{made['id']}", json={"active": True}).status_code == 422
    assert web.put(f"{base}/99", json={"active": False}).status_code == 404
    comment()
    assert web.get(f"{base}/status").json()["counts"] == {"navbatda": 1}
    assert web.delete(f"{base}/{made['id']}").json() == {"ok": True} and web.get(base).json() == {"rules": []}
