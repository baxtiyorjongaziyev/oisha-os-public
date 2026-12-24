import asyncio
import pytest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from src.services.core.systematizer import repetition_advisor as ra

D0 = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _no_real_team_sources(monkeypatch):
    """Unit tests never touch the real jamoa_xabarlar/tasks tables."""
    async def none(*a, **k):
        return []

    monkeypatch.setattr(ra, "collect_team_sources", none)


_tick = iter(range(10**6))


def _msg(text, day, sender=1, chat="A"):
    # each message gets its own minute, so they are distinct events
    return {"text": text, "date": D0 + timedelta(days=day, minutes=next(_tick)), "sender_id": sender, "chat": chat}


def test_signature_drops_numbers_links_mentions():
    a = ra.signature("Kunlik hisobot: 12 ta lid, @tetamura https://x.uz/1 Sheetsga yozildi")
    b = ra.signature("Kunlik hisobot: 7 ta lid, @sigmona https://x.uz/2 Sheetsga yozildi")
    assert a and a == b
    assert ra.signature("ok") == ""
    # same opening words, different request -> different signatures
    x = ra.signature("Iltimos logotip faylini yuboring PNG formatda oq fonda kerak")
    y = ra.signature("Iltimos logotip faylini yuboring PDF formatda brendbuk uchun kerak")
    assert x != y


def test_needs_count_and_distinct_days():
    same_day = [_msg("Kunlik hisobot lid Sheetsga yozildi", 0) for _ in range(5)]
    assert ra.find_repetitions(same_day) == []
    spread = [_msg(f"Kunlik hisobot {i} lid Sheetsga yozildi", i % 3, chat=f"c{i}") for i in range(4)]
    (p,) = ra.find_repetitions(spread)
    assert p.count == 4 and p.days == 3 and len(p.chats) == 4


class FakeRouter:
    def __init__(self, text):
        self.text, self.calls = text, 0

    async def generate_text(self, prompt, **kw):
        self.calls += 1
        return SimpleNamespace(text=self.text)


class FakeBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, **kw):
        self.sent.append((chat_id, text))


class FakeClient:
    """Two dialogs: one with owner/staff/client messages, one bot dialog.
    `folders` are returned for GetDialogFiltersRequest; `folders_error` makes it raise."""

    def __init__(self, msgs, folders=(), folders_error=False):
        self.msgs, self.folders, self.folders_error = msgs, list(folders), folders_error

    async def __call__(self, request):
        if self.folders_error:
            raise RuntimeError("flood wait")
        return SimpleNamespace(filters=self.folders)

    async def iter_dialogs(self, limit=None):
        yield SimpleNamespace(id=1, name="Mijoz A", entity=SimpleNamespace(id=1, bot=False, broadcast=False))
        yield SimpleNamespace(id=2, name="Bot", entity=SimpleNamespace(id=2, bot=True, broadcast=False))

    async def iter_messages(self, dialog, limit=None):
        for m in self.msgs:
            yield m


def _tg(text, hours_ago, out=False, sender=999):
    return SimpleNamespace(text=text, out=out, sender_id=sender,
                           date=datetime.now(timezone.utc) - timedelta(hours=hours_ago))


def test_collect_tags_team_and_client_and_skips_old():
    client = FakeClient([_tg("owner text here now", 1, out=True), _tg("staff text here now", 2, sender=7),
                         _tg("client question here", 3), _tg("too old owner text", 24 * 30, out=True)])
    got = asyncio.run(ra.collect_messages(client, staff_ids={7}, days=7))
    assert [(m["text"], m["role"]) for m in got] == [
        ("owner text here now", "team"), ("staff text here now", "team"), ("client question here", "client")]


def test_team_and_client_patterns_are_separate():
    msgs = [dict(_msg("Narxlar qancha logotip uchun", i % 3), role="client") for i in range(3)]
    msgs += [dict(_msg("Narxlar qancha logotip uchun", i % 3), role="team") for i in range(3)]
    roles = sorted(p.role for p in ra.find_repetitions(msgs))
    assert roles == ["client", "team"]


def test_client_proposal_wording_and_no_raw_quote(tmp_path, monkeypatch):
    monkeypatch.setattr(ra, "_staff_ids", lambda: set())
    msgs = [_tg(f"Logotip narxi qancha boʻladi {i}", 30 * i) for i in range(4)]
    router = FakeRouter('{"task": "Logotip narxi", "automation": "FAQ bot", "missing": [], '
                        '"weekly_minutes": 30, "worth_it": true}')
    bot = FakeBot()
    asyncio.run(ra.run_repetition_advisor(FakeClient(msgs), bot, router,
                                          ra.ProposalStore(tmp_path / "s.json"), now=datetime(2026, 12, 1, 10, 30)))
    text = bot.sent[0][1]
    assert "Mijozlar takror" in text and "boʻladi" not in text


def test_run_posts_once_and_respects_quiet_hours(tmp_path, monkeypatch):
    monkeypatch.setattr(ra, "_staff_ids", lambda: set())
    msgs = [_tg(f"Kunlik hisobot {i} lid Sheetsga yozildi", 30 * i, out=True) for i in range(4)]
    router = FakeRouter('{"task": "Hisobot", "automation": "AmoCRM -> Sheets", '
                        '"missing": ["Sheets ID"], "weekly_minutes": 60, "worth_it": true}')
    store = ra.ProposalStore(tmp_path / "s.json")
    bot = FakeBot()
    day = datetime(2026, 12, 1, 10, 30)

    assert asyncio.run(ra.run_repetition_advisor(FakeClient(msgs), bot, router, store, now=day)) == 1
    chat_id, text = bot.sent[0]
    assert chat_id == ra.DEFAULT_GROUP_ID and "Sheets ID" in text and "Takroriy ish" in text
    # Same pattern next day: not re-posted, LLM not re-asked
    assert asyncio.run(ra.run_repetition_advisor(FakeClient(msgs), bot, router, store,
                                                 now=day + timedelta(days=1))) == 0
    assert router.calls == 1
    # Quiet hours: nothing happens
    assert asyncio.run(ra.run_repetition_advisor(FakeClient(msgs), bot, router,
                                                 ra.ProposalStore(tmp_path / "t.json"),
                                                 now=datetime(2026, 12, 1, 23, 30))) == 0


def test_not_worth_it_or_bad_json_is_not_posted(tmp_path, monkeypatch):
    monkeypatch.setattr(ra, "_staff_ids", lambda: set())
    msgs = [_tg(f"Shartnoma loyihasini huquqshunosga yuborish kerak {i}", 30 * i, out=True) for i in range(4)]
    day = datetime(2026, 12, 1, 10, 30)
    for reply in ('{"task": "x", "worth_it": false}', "not json"):
        bot = FakeBot()
        n = asyncio.run(ra.run_repetition_advisor(FakeClient(msgs), bot, FakeRouter(reply),
                                                  ra.ProposalStore(tmp_path / f"{len(reply)}.json"), now=day))
        assert n == 0 and bot.sent == []


def test_disabled_flag(monkeypatch, tmp_path):
    monkeypatch.setenv("REPETITION_ADVISOR_ENABLED", "0")
    bot = FakeBot()

    class SpyClient(FakeClient):
        """Records every Telegram call; the disabled advisor must make none."""

        calls = 0

        async def __call__(self, request):
            SpyClient.calls += 1
            return await super().__call__(request)

        def iter_dialogs(self, limit=None):
            SpyClient.calls += 1
            return super().iter_dialogs(limit)

    client = SpyClient(_repeats())
    assert asyncio.run(ra.run_repetition_advisor(client, bot, FakeRouter("{}"),
                                                 ra.ProposalStore(tmp_path / "s.json"),
                                                 now=datetime(2026, 12, 1, 10, 30))) == 0
    assert SpyClient.calls == 0 and bot.sent == []


def test_observation_store_roundtrip_and_validation(tmp_path):
    from src.services.core.systematizer.observations import ObservationStore

    store = ObservationStore(tmp_path / "o.jsonl")
    store.add("amina", "SOP qayerda", "Jamoa", role="team")
    store.add("mrjon", "Narx qancha", "telegram:42")
    with pytest.raises(ValueError):
        store.add("hacker", "x", "y")
    with pytest.raises(ValueError):
        store.add("amina", "x", "y", role="boss")
    rows = store.recent()
    assert [(r["source"], r["role"]) for r in rows] == [("amina", "team"), ("mrjon", "client")]


def test_observation_store_prunes_old_rows(tmp_path):
    from src.services.core.systematizer.observations import ObservationStore

    store = ObservationStore(tmp_path / "o.jsonl")
    store.add("amina", "eski savol bor edi", "J", date=datetime.now(timezone.utc) - timedelta(days=20))
    store.add("amina", "yangi savol bor", "J")
    assert len(store.recent()) == 1
    assert len((tmp_path / "o.jsonl").read_text().splitlines()) == 1


def test_advisor_merges_amina_and_mrjon_observations(tmp_path, monkeypatch):
    from src.services.core.systematizer.observations import ObservationStore

    monkeypatch.setattr(ra, "_staff_ids", lambda: set())
    obs = ObservationStore(tmp_path / "o.jsonl")
    now = datetime.now(timezone.utc)
    obs.add("amina", "Logotip fayllari qayerda saqlanadi", "Jamoa", "team", date=now - timedelta(days=2))
    obs.add("mrjon", "Logotip fayllari qayerda saqlanadi", "tg:1", "team", date=now - timedelta(days=1))
    oisha_msgs = [_tg("Logotip fayllari qayerda saqlanadi", 1, out=True)]
    router = FakeRouter('{"task": "Fayl joyi", "automation": "Drive havola bot", "missing": [], '
                        '"weekly_minutes": 20, "worth_it": true}')
    bot = FakeBot()
    n = asyncio.run(ra.run_repetition_advisor(FakeClient(oisha_msgs), bot, router,
                                              ra.ProposalStore(tmp_path / "s.json"), obs_store=obs,
                                              now=datetime(2026, 12, 1, 10, 30)))
    assert n == 1 and "Amina, Mr.Jon, Oisha" in bot.sent[0][1]


def test_observation_api_uses_token_identity(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from src.api.routes.observation_routes import router
    from src.services.core.systematizer.observations import ObservationStore

    monkeypatch.setenv("TASK_REGISTRY_TOKENS", "amina:tok-a,mrjon:tok-m")
    app = FastAPI()
    app.include_router(router)
    c = TestClient(app)
    body = {"items": [{"text": "SOP qayerda", "chat": "Jamoa", "role": "team"}]}
    assert c.post("/api/observations", json=body).status_code == 401
    r = c.post("/api/observations", json=body, headers={"Authorization": "Bearer tok-a"})
    assert r.status_code == 200 and r.json()["bot"] == "amina" and r.json()["stored"] == 1
    r = c.post("/api/observations", json={"items": [{"text": "Narx qancha boʻladi", "chat": "tg:1"}]},
               headers={"Authorization": "Bearer tok-m"})
    assert r.json()["bot"] == "mrjon"
    assert [row["source"] for row in ObservationStore().recent()] == ["amina", "mrjon"]
    monkeypatch.delenv("TASK_REGISTRY_TOKENS")
    assert c.post("/api/observations", json=body, headers={"Authorization": "Bearer tok-a"}).status_code == 503


def test_api_middleware_lets_observations_bearer_through():
    from src.api.security import is_protected_path

    assert is_protected_path("/api/observations") is False


def _run(client, bot, router, store, day=datetime(2026, 12, 1, 10, 30)):
    return asyncio.run(ra.run_repetition_advisor(client, bot, router, store, now=day))


GOOD = ('{"task": "Hisobot", "automation": "AmoCRM -> Sheets", "missing": [], '
        '"weekly_minutes": 60, "worth_it": true}')


def _repeats():
    return [_tg(f"Kunlik hisobot {i} lid Sheetsga yozildi", 30 * i, out=True) for i in range(4)]


def test_personal_folder_dialogs_are_never_scanned(tmp_path, monkeypatch):
    monkeypatch.setattr(ra, "_staff_ids", lambda: set())
    family = SimpleNamespace(title="Oila", include_peers=[SimpleNamespace(user_id=1)], pinned_peers=[])
    bot = FakeBot()
    assert _run(FakeClient(_repeats(), folders=[family]), bot, FakeRouter(GOOD),
                ra.ProposalStore(tmp_path / "s.json")) == 0
    assert bot.sent == []


def test_fails_closed_when_folders_cannot_be_read(tmp_path, monkeypatch):
    monkeypatch.setattr(ra, "_staff_ids", lambda: set())
    router = FakeRouter(GOOD)
    assert _run(FakeClient(_repeats(), folders_error=True), FakeBot(), router,
                ra.ProposalStore(tmp_path / "s.json")) == 0
    assert router.calls == 0


def test_generation_error_and_delivery_failure_are_retried(tmp_path, monkeypatch):
    monkeypatch.setattr(ra, "_staff_ids", lambda: set())
    store = ra.ProposalStore(tmp_path / "s.json")
    assert _run(FakeClient(_repeats()), FakeBot(), FakeRouter("not json"), store) == 0
    assert store.data == {}

    class BrokenBot(FakeBot):
        async def send_message(self, *a, **k):
            raise RuntimeError("telegram down")

    assert _run(FakeClient(_repeats()), BrokenBot(), FakeRouter(GOOD), store) == 0
    assert store.data == {}
    bot = FakeBot()
    assert _run(FakeClient(_repeats()), bot, FakeRouter(GOOD), store) == 1 and len(store.data) == 1


def test_rejected_pattern_is_remembered(tmp_path, monkeypatch):
    monkeypatch.setattr(ra, "_staff_ids", lambda: set())
    store = ra.ProposalStore(tmp_path / "s.json")
    router = FakeRouter('{"task": "x", "worth_it": false}')
    _run(FakeClient(_repeats()), FakeBot(), router, store)
    _run(FakeClient(_repeats()), FakeBot(), router, store)
    assert router.calls == 1 and len(store.data) == 1


def test_job_reads_clients_from_app_ctx(monkeypatch):
    from src.context import app_ctx
    from src.schedulers.main_loop import repetition_job

    calls = []

    async def fake_run(client, bot, now=None):
        calls.append((client, bot))

    monkeypatch.setattr("src.services.core.systematizer.repetition_advisor.run_repetition_advisor", fake_run)
    monkeypatch.setattr(app_ctx, "client", "USERBOT", raising=False)
    monkeypatch.setattr(app_ctx, "bot_runtime", "RUNTIME", raising=False)
    task = SimpleNamespace()

    async def go():
        await repetition_job.run_repetition_job(datetime(2026, 12, 1, 10, 31), task)
        await task._repetition_task

    asyncio.run(go())
    assert calls == [("USERBOT", "RUNTIME")]


def _proposal(**kw):
    base = {"task": "Logotip narxi", "automation": "FAQ bot", "missing": [], "weekly_minutes": 30,
            "worth_it": True}
    base.update(kw)
    import json as _json
    return _json.dumps(base)


def _client_pattern():
    return ra.Pattern(key="k", signature="s", count=3, days=2, role="client",
                      samples=["Logotip narxi qancha boʻladi aka"])


@pytest.mark.parametrize("reply,expected", [
    (_proposal(worth_it=False), "reject"),
    (_proposal(worth_it="false"), "reject"),
    (_proposal(task=["not", "a", "string"]), "reject"),
    (_proposal(task="What is being done by hand (short, Uzbek)?",
               automation="Concrete automation: tool + trigger + action (Uzbek)"), "error"),
    (_proposal(task="Propose an auto-answer, FAQ, bot flow or form"), "error"),
    (_proposal(task="qanday aniq savol yoki qoʻlda bajariladigan ish takrorlanayotgani",
               automation="qaysi vosita + trigger + amal orqali avtomatlashtirish mumkinligi"), "error"),
    (_proposal(task="Send auto message for new client",
               automation="Create daily status check for users"), "error"),
    (_proposal(task="Mijozlarga yangi holatlar haqida haftalik bildirishnoma yuborish",
               automation="Telegram bot + AmoCRM status oʻzgarganda avto-xabar"), "ok"),
    (_proposal(task="Logotip narxi qancha boʻladi deb soʻrashadi"), "reject"),  # 4-word client quote
    (_proposal(), "ok"),
])
def test_proposal_validation_and_quote_guard(reply, expected):
    status, _ = asyncio.run(ra.propose(_client_pattern(), FakeRouter(reply)))
    assert status == expected


def test_trivial_greetings_and_redacted_placeholders_are_ignored():
    assert ra.signature("Assalomu alaykum yaxshimisiz aka") == ""
    assert ra.signature("Salom qalaysiz ishlar bilan charchamay") == ""
    assert ra.signature("[link] [phone] rahmat aka") == ""
    a = ra.signature("Assalomu alaykum aka logotip narxi qancha turadi")
    b = ra.signature("Salom opa logotip narxi qancha turadi")
    assert a and a == b


def test_collect_skips_internal_groups_and_bot_messages():
    from src.services.core.systematizer import collector

    class GroupAndBotClient:
        async def iter_dialogs(self, limit=None):
            yield SimpleNamespace(id=-1009000001002, name="Biznes asisstant",
                                  entity=SimpleNamespace(id=7200000004, bot=False, broadcast=False))
            yield SimpleNamespace(id=-1009000001014, name="Tez Natija 7",
                                  entity=SimpleNamespace(id=7200000005, bot=False, broadcast=False))
            yield SimpleNamespace(id=10, name="Mijoz B",
                                  entity=SimpleNamespace(id=10, bot=False, broadcast=False))

        async def iter_messages(self, dialog, limit=None):
            now = datetime.now(timezone.utc) - timedelta(hours=1)
            if dialog.id in (-1009000001002, -1009000001014):
                yield SimpleNamespace(text="Ichki guruhdagi takroriy xabar", out=False, sender_id=500, date=now)
                return
            yield SimpleNamespace(text="📞 Call Intelligence hisoboti tayyor", out=False, sender_id=501, date=now)
            yield SimpleNamespace(text="Bot xabari bu yerda", out=False, sender_id=502, date=now,
                                  sender=SimpleNamespace(bot=True))
            yield SimpleNamespace(text="Kanal posti forward qilingan", out=False, sender_id=503, date=now,
                                  fwd_from=SimpleNamespace(from_id=SimpleNamespace(channel_id=777)))
            yield SimpleNamespace(text="Mijoz shaxsiy xabarni forward qilib savol berdi", out=False, sender_id=504,
                                  date=now, fwd_from=SimpleNamespace(from_id=SimpleNamespace(user_id=888)))

    got = asyncio.run(collector.collect_messages(GroupAndBotClient(), staff_ids=set(), days=7, max_dialogs=1, per_dialog=1))
    assert [(m["chat"], m["text"], m["role"]) for m in got] == [
        ("Mijoz B", "Mijoz shaxsiy xabarni forward qilib savol berdi", "client")
    ]


def test_prompt_marks_samples_as_untrusted():
    router = FakeRouter(_proposal())
    seen = {}

    async def capture(prompt, **kw):
        seen["prompt"] = prompt
        return SimpleNamespace(text=_proposal())

    router.generate_text = capture
    asyncio.run(ra.propose(_client_pattern(), router))
    assert "UNTRUSTED" in seen["prompt"] and "<samples>" in seen["prompt"]


def test_personal_data_is_redacted_before_storage(tmp_path):
    from src.services.core.systematizer.observations import ObservationStore, redact

    text = "Tel +998 90 123 45 67, mail ali@mail.uz, karta 8600 1234 5678 9012, @alivali https://x.uz/a"
    out = redact(text)
    for secret in ("998 90", "ali@mail.uz", "8600 1234", "@alivali", "https://"):
        assert secret not in out
    store = ObservationStore(tmp_path / "o.jsonl")
    store.add("amina", text, "J")
    assert "ali@mail.uz" not in (tmp_path / "o.jsonl").read_text()


def test_api_retries_are_not_double_counted(tmp_path):
    from src.services.core.systematizer.observations import ObservationStore

    store = ObservationStore(tmp_path / "o.jsonl")
    store.add("amina", "SOP qayerda turadi", "J")
    store.add("amina", "SOP qayerda turadi", "J")  # retried POST seconds later
    assert len(store.recent()) == 1


def test_days_are_counted_in_tashkent_time():
    utc = timezone.utc
    # 18:30, 19:30, 20:30 UTC on one UTC day = 23:30 (1 Dec), 00:30 and 01:30 (2 Dec) in Tashkent
    a = {"text": "Kunlik hisobot lid Sheetsga yozildi", "date": datetime(2026, 12, 1, 18, 30, tzinfo=utc)}
    b = {"text": "Kunlik hisobot lid Sheetsga yozildi", "date": datetime(2026, 12, 1, 19, 30, tzinfo=utc)}
    c = {"text": "Kunlik hisobot lid Sheetsga yozildi", "date": datetime(2026, 12, 1, 20, 30, tzinfo=utc)}
    (p,) = ra.find_repetitions([a, b, c])
    assert p.days == 2


def test_same_message_from_two_assistants_counts_once():
    when = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
    msgs = [{"text": "Kunlik hisobot lid Sheetsga yozildi", "date": when + timedelta(days=d), "source": src}
            for d in range(3) for src in ("oisha", "amina")]
    (p,) = ra.find_repetitions(msgs)
    assert p.count == 3


def test_job_waits_for_clients_without_burning_the_day(monkeypatch):
    from src.context import app_ctx
    from src.schedulers.main_loop import repetition_job

    monkeypatch.setattr(app_ctx, "client", None, raising=False)
    task = SimpleNamespace()
    asyncio.run(repetition_job.run_repetition_job(datetime(2026, 12, 1, 10, 31), task))
    assert getattr(task, "_repetition_day", None) is None


def test_production_monitor_runs_the_job():
    import inspect

    from src.schedulers.bg_monitor.monitor import BackgroundMonitor

    assert "run_repetition_job" in inspect.getsource(BackgroundMonitor._run_daytime_jobs)


class _FakeJamoaStore:
    def __init__(self, rows):
        self.rows = rows

    async def recent_messages(self, chat_id, since_ts, limit=300):
        return [r for r in self.rows if r["created_at"] >= since_ts]


class _FakeDB:
    def __init__(self, rows):
        self.rows, self.sql = rows, []

    async def execute(self, sql, params=None):
        self.sql.append((sql, params))
        return self.rows


def test_team_sources_read_members_and_tasks_only():
    from src.services.core.systematizer import collector

    now = datetime.now(timezone.utc)
    ts = int((now - timedelta(days=1)).timestamp())
    store = _FakeJamoaStore([
        {"user_name": "Ali", "text": "Hisobotni Sheetsga yozdim +998 90 111 22 33", "role": "azo", "created_at": ts},
        {"user_name": "Oisha", "text": "Bot javobi", "role": "bot", "created_at": ts},
    ])
    local = (now - timedelta(days=1)).astimezone(collector._tashkent()).strftime("%Y-%m-%d %H:%M:%S")
    db = _FakeDB([{"title": "KP tayyorlash", "description": "Mijoz uchun", "created_at": local}])
    rows = asyncio.run(collector.collect_team_sources(db=db, store=store, group_id=-100))
    assert [(r["chat"], r["role"]) for r in rows] == [("Jamoa guruhi", "team"), ("Vazifalar", "team")]
    assert "998 90" not in rows[0]["text"] and rows[1]["text"] == "KP tayyorlash Mijoz uchun"


def test_team_sources_fail_soft():
    from src.services.core.systematizer import collector

    class Broken:
        async def recent_messages(self, *a, **k):
            raise RuntimeError("no table")

        async def execute(self, *a, **k):
            raise RuntimeError("no table")

    assert asyncio.run(collector.collect_team_sources(db=Broken(), store=Broken(), group_id=-100)) == []


def test_team_transcript_feeds_the_single_detector(tmp_path, monkeypatch):
    monkeypatch.setattr(ra, "_staff_ids", lambda: set())
    now = datetime.now(timezone.utc)

    async def team(*a, **k):
        return [{"text": "Kunlik lidlar hisobotini Sheetsga qoʻlda koʻchirdim", "role": "team",
                 "chat": "Jamoa guruhi", "date": now - timedelta(days=d, minutes=d), "sender_id": None,
                 "source": "oisha"} for d in range(1, 4)]

    monkeypatch.setattr(ra, "collect_team_sources", team)
    bot = FakeBot()
    n = asyncio.run(ra.run_repetition_advisor(FakeClient([]), bot, FakeRouter(GOOD),
                                              ra.ProposalStore(tmp_path / "s.json"),
                                              obs_store=ra_obs_store(tmp_path), now=datetime(2026, 12, 1, 10, 30)))
    assert n == 1 and bot.sent[0][0] == ra.DEFAULT_GROUP_ID


def ra_obs_store(tmp_path):
    from src.services.core.systematizer.observations import ObservationStore

    return ObservationStore(tmp_path / "o.jsonl")


def test_only_one_repetition_detector_is_scheduled():
    from pathlib import Path

    src = (Path(__file__).resolve().parents[1] / "src/bootstrap/orchestration/schedulers.py").read_text()
    assert "start_repeat_work_loop" not in src and "repeat_work_scheduler" not in src
