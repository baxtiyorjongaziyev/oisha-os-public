from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import src.schedulers.frog_scheduler as frog_scheduler
from src.services.core.telegram.bot_runtime import AiogramBotRuntime


@pytest.fixture(autouse=True)
def _isolated_frog_state(tmp_path, monkeypatch):
    path = tmp_path / "frog_brief_state.json"
    monkeypatch.setattr(frog_scheduler, "STATE_FILE", path, raising=False)
    return path


class _Cursor:
    def __init__(self, rows):
        self._rows = rows

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return None

    async def fetchall(self):
        return self._rows

    async def fetchone(self):
        return self._rows[0] if self._rows else None


class _Conn:
    def __init__(self, rows):
        self.rows = rows
        self.executed = []

    async def execute(self, query, params=None):
        self.executed.append((query, params))
        return _Cursor(self.rows)

    async def commit(self):
        return None


class _Db:
    def __init__(self, rows):
        self.conn = _Conn(rows)

    async def get_connection(self):
        return self.conn


class _BotClient:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, **kwargs):
        self.sent.append((chat_id, text, kwargs))
        return SimpleNamespace(id=99)


class _Frog:
    most_important_task_id = 7
    profit_estimate = 1500
    motivation_message = "Bugun shu qurbaqani yeymiz!"


def test_daily_frog_starts_once_for_business_assistant_only(monkeypatch):
    from src.bootstrap.orchestration import schedulers

    bot = _BotClient()
    frog_loop = AsyncMock()
    monkeypatch.setattr(schedulers.settings, "TEAM_GROUP_ID", -100123)
    monkeypatch.setattr(frog_scheduler, "daily_frog_loop", frog_loop)
    monkeypatch.setattr(schedulers, "_spawn", lambda coro, name: coro.close())

    schedulers._spawn_core_loops(bot)

    frog_loop.assert_called_once_with(bot, -1009000001002)
    assert schedulers.settings.TEAM_GROUP_ID == -100123


@pytest.mark.asyncio
async def test_frog_brief_uses_bot_client(monkeypatch):
    db = _Db([(7, "Task", "Desc", 1, 1500)])
    bot_client = _BotClient()

    monkeypatch.setattr(frog_scheduler, "get_db", lambda: db)
    monkeypatch.setattr(
        frog_scheduler,
        "FrogAgent",
        lambda: SimpleNamespace(identify_frog=lambda tasks: _async_value(_Frog())),
    )

    await frog_scheduler.send_daily_frog_brief(bot_client=bot_client, team_group_id=-100123)

    assert len(bot_client.sent) == 1
    assert bot_client.sent[0][0] == -100123
    assert "Qurbaqani yeymiz!" in bot_client.sent[0][1]
    assert bot_client.sent[0][2]["parse_mode"] == "html"


class _AiogramBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, **kwargs):
        self.sent.append(kwargs)
        return SimpleNamespace(message_id=100)


@pytest.mark.asyncio
async def test_frog_brief_accepts_aiogram_runtime(monkeypatch):
    db = _Db([(7, "Task", "Desc", 1, 1500)])
    aiogram_bot = _AiogramBot()

    monkeypatch.setattr(frog_scheduler, "get_db", lambda: db)
    monkeypatch.setattr(
        frog_scheduler,
        "FrogAgent",
        lambda: SimpleNamespace(identify_frog=lambda tasks: _async_value(_Frog())),
    )

    await frog_scheduler.send_daily_frog_brief(
        bot_client=AiogramBotRuntime(aiogram_bot),
        team_group_id=-100123,
    )

    assert len(aiogram_bot.sent) == 1
    assert aiogram_bot.sent[0]["chat_id"] == -100123
    assert aiogram_bot.sent[0]["parse_mode"] == "HTML"


class _MockComposioService:
    async def fetch_tasks(self):
        return [
            {
                "title": "Uchrashuv Buyurtmachi A $1500",
                "description": "Important call",
                "priority": "High",
                "profit_estimate": 1500,
                "external_task_id": "trello_123",
                "source_manager": "trello",
            }
        ]


@pytest.mark.asyncio
async def test_frog_brief_with_composio(monkeypatch):
    db = _Db([])
    bot_client = _BotClient()

    class MockSettings:
        FROG_SOURCE = "composio"
        COMPOSIO_API_KEY = "test_key"
        COMPOSIO_GOOGLE_TASKLIST_ID = None
        COMPOSIO_TRELLO_BOARD_ID = None

    import src.settings as src_settings
    monkeypatch.setattr(src_settings, "settings", MockSettings())
    monkeypatch.setattr(frog_scheduler, "get_db", lambda: db)
    import src.services.core.composio_tasks as composio_tasks
    monkeypatch.setattr(
        composio_tasks,
        "ComposioTaskService",
        _MockComposioService,
    )
    monkeypatch.setattr(
        frog_scheduler,
        "FrogAgent",
        lambda: SimpleNamespace(identify_frog=lambda tasks: _async_value(_Frog())),
    )

    await frog_scheduler.send_daily_frog_brief(bot_client=bot_client, team_group_id=-100123)

    assert len(db.conn.executed) > 0
    queries = [q[0] for q in db.conn.executed]
    assert any("INSERT INTO tasks" in q for q in queries)


async def _async_value(value):
    return value


@pytest.mark.asyncio
async def test_example_task_is_never_sent(monkeypatch):
    db = _Db([(7, "Buyurtmachi A bilan uchrashuv", "", 1, 1500)])
    bot = _BotClient()
    monkeypatch.setattr(frog_scheduler, "get_db", lambda: db)
    await frog_scheduler.send_daily_frog_brief(bot, -100123)
    assert not bot.sent


@pytest.mark.asyncio
async def test_frog_text_uses_source_not_generated_claims(monkeypatch):
    db = _Db([(7, "Atlas bilan uchrashuv", "", 1, 0)])
    bot = _BotClient()
    frog = _Frog()
    frog.motivation_message = "Buyurtmachi A sizga $1500 foyda keltiradi"
    monkeypatch.setattr(frog_scheduler, "get_db", lambda: db)
    monkeypatch.setattr(frog_scheduler, "FrogAgent", lambda: SimpleNamespace(
        identify_frog=lambda tasks: _async_value(frog)))
    await frog_scheduler.send_daily_frog_brief(bot, -100123)
    assert "Atlas bilan uchrashuv" in bot.sent[0][1]
    assert "1500" not in bot.sent[0][1]
    assert "Buyurtmachi A" not in bot.sent[0][1]


@pytest.mark.asyncio
async def test_demo_tasks_are_never_sent(monkeypatch):
    db = _Db([
        (1, "Buyurtmachi A bilan uchrashuv", "", 1, 1500),
        (2, "Dastur xatolarini tuzatish", "", 1, 200),
        (3, "Sotuvchilar uchun qo'llanma yozish", "", 1, 500),
    ])
    bot = _BotClient()
    called = False

    def _fail_if_called():
        nonlocal called
        called = True
        return SimpleNamespace(identify_frog=lambda tasks: _async_value(_Frog()))

    monkeypatch.setattr(frog_scheduler, "get_db", lambda: db)
    monkeypatch.setattr(frog_scheduler, "FrogAgent", _fail_if_called)

    await frog_scheduler.send_daily_frog_brief(bot, -100123)
    assert not bot.sent
    assert not called


@pytest.mark.asyncio
async def test_same_frog_not_resent_across_days(monkeypatch):
    db = _Db([(7, "Atlas brendbook", "", "High", 1200)])
    bot = _BotClient()
    day_box = {"now": datetime(2026, 12, 12, 9, 0)}

    monkeypatch.setattr(frog_scheduler, "get_db", lambda: db)
    monkeypatch.setattr("src.time_utils.get_local_now", lambda: day_box["now"])
    monkeypatch.setattr(
        frog_scheduler,
        "FrogAgent",
        lambda: SimpleNamespace(identify_frog=lambda tasks: _async_value(_Frog())),
    )

    await frog_scheduler.send_daily_frog_brief(bot, -100123)
    day_box["now"] = datetime(2026, 12, 13, 9, 0)
    await frog_scheduler.send_daily_frog_brief(bot, -100123)

    assert len(bot.sent) == 1


@pytest.mark.asyncio
async def test_same_day_restart_does_not_resend_new_task(monkeypatch):
    db = _Db([(7, "Atlas brendbook", "", "High", 1200)])
    bot = _BotClient()
    now = datetime(2026, 12, 12, 9, 0)
    monkeypatch.setattr("src.time_utils.get_local_now", lambda: now)
    monkeypatch.setattr(frog_scheduler, "get_db", lambda: db)
    monkeypatch.setattr(
        frog_scheduler,
        "FrogAgent",
        lambda: SimpleNamespace(identify_frog=lambda tasks: _async_value(_Frog())),
    )

    await frog_scheduler.send_daily_frog_brief(bot, -100123)
    db.conn.rows = [(8, "Titan logotip", "", "High", 1500)]
    frog8 = SimpleNamespace(most_important_task_id=8, profit_estimate=1500, motivation_message="Go")
    monkeypatch.setattr(
        frog_scheduler,
        "FrogAgent",
        lambda: SimpleNamespace(identify_frog=lambda tasks: _async_value(frog8)),
    )
    await frog_scheduler.send_daily_frog_brief(bot, -100123)

    assert len(bot.sent) == 1


@pytest.mark.asyncio
async def test_new_day_with_different_frog_is_sent(monkeypatch):
    db = _Db([(7, "Atlas brendbook", "", "High", 1200)])
    bot = _BotClient()
    day_box = {"now": datetime(2026, 12, 12, 9, 0)}

    monkeypatch.setattr("src.time_utils.get_local_now", lambda: day_box["now"])
    monkeypatch.setattr(frog_scheduler, "get_db", lambda: db)
    monkeypatch.setattr(
        frog_scheduler,
        "FrogAgent",
        lambda: SimpleNamespace(identify_frog=lambda tasks: _async_value(_Frog())),
    )

    await frog_scheduler.send_daily_frog_brief(bot, -100123)

    day_box["now"] = datetime(2026, 12, 13, 9, 0)
    db.conn.rows = [(8, "Titan logotip", "", "High", 1500)]
    frog8 = SimpleNamespace(most_important_task_id=8, profit_estimate=1500, motivation_message="Go")
    monkeypatch.setattr(
        frog_scheduler,
        "FrogAgent",
        lambda: SimpleNamespace(identify_frog=lambda tasks: _async_value(frog8)),
    )
    await frog_scheduler.send_daily_frog_brief(bot, -100123)

    assert len(bot.sent) == 2
    assert "Titan logotip" in bot.sent[1][1]


@pytest.mark.asyncio
async def test_failed_send_allows_retry(monkeypatch):
    db = _Db([(7, "Atlas brendbook", "", "High", 1200)])

    class _FlakyBot:
        def __init__(self):
            self.calls = 0
            self.sent = []

        async def send_message(self, chat_id, text, **kwargs):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("Telegram timeout")
            self.sent.append((chat_id, text, kwargs))
            return SimpleNamespace(id=101)

    bot = _FlakyBot()
    monkeypatch.setattr(frog_scheduler, "get_db", lambda: db)
    monkeypatch.setattr(
        frog_scheduler,
        "FrogAgent",
        lambda: SimpleNamespace(identify_frog=lambda tasks: _async_value(_Frog())),
    )

    await frog_scheduler.send_daily_frog_brief(bot, -100123)
    assert not bot.sent

    await frog_scheduler.send_daily_frog_brief(bot, -100123)
    assert len(bot.sent) == 1


@pytest.mark.asyncio
async def test_vilgood_and_crm_tasks_skip_demo_tasks(monkeypatch):
    from src.services.core.vilgood_engine import VilgoodDispatcher
    import src.api.routes.crm_dashboard as crm_dashboard

    class _DualCursor(_Cursor):
        def __await__(self):
            async def _self():
                return self

            return _self().__await__()

    class _DualConn(_Conn):
        def execute(self, query, params=None):
            self.executed.append((query, params))
            return _DualCursor(self.rows)

    class _DualDb:
        def __init__(self, rows):
            self.conn = _DualConn(rows)

        async def get_connection(self):
            return self.conn

    demo_and_real = [
        (3, "Sotuvchilar uchun qo'llanma yozish", "", "2026-12-12", "High", 500),
        (9, "Atlas brendbook", "Real", "2026-12-13", "Medium", 800),
    ]
    dispatcher = VilgoodDispatcher(_DualDb(demo_and_real))
    next_task = await dispatcher.get_next_best_task(100000001)
    assert next_task is not None
    assert next_task["id"] == 9

    dashboard_rows = [
        (3, "Sotuvchilar uchun qo'llanma yozish", "", "Jamoa", None, "High", "Pending", 500, 1, None),
        (9, "Atlas brendbook", "Real", "Jamoa", None, "Medium", "Pending", 800, 0, None),
    ]
    monkeypatch.setattr(crm_dashboard.api_state, "db_instance", _DualDb(dashboard_rows))
    res = await crm_dashboard.crm_tasks(principal=SimpleNamespace())
    assert [t["id"] for t in res["tasks"]] == [9]


@pytest.mark.asyncio
async def test_amocrm_fallback_when_db_only_has_demo_tasks(monkeypatch):
    import src.services.core.daily_priority.gatherer as gatherer

    db = _Db([(1, "Sotuvchilar uchun qo'llanma yozish", "", "High", 500)])
    bot = _BotClient()

    async def _fake_collect(stages, fetch_fn, now_ts):
        return [
            {
                "lead_id": 42001,
                "name": "Navruz Savdo MCHJ",
                "stage": "Pul o'tkazma / Shartnoma",
                "price": 15000000,
                "idle_days": 4,
            }
        ]

    monkeypatch.delenv("SKIP_LIVE", raising=False)
    monkeypatch.setattr(gatherer, "_collect", _fake_collect)
    monkeypatch.setattr(frog_scheduler, "get_db", lambda: db)
    monkeypatch.setattr(
        frog_scheduler,
        "FrogAgent",
        lambda: SimpleNamespace(
            identify_frog=lambda _tasks: _async_value(
                SimpleNamespace(most_important_task_id=42001)
            )
        ),
    )

    sent = await frog_scheduler.send_daily_frog_brief(bot, -100123)
    assert sent is True
    assert len(bot.sent) == 1
    msg = bot.sent[0][1]
    assert "Navruz Savdo MCHJ" in msg
    assert "15 000 000 so\u02bbm" in msg
    assert "$" not in msg
    assert "Sotuvchilar uchun" not in msg
    assert not any("UPDATE tasks SET is_frog" in q for q, _ in db.conn.executed)


@pytest.mark.asyncio
async def test_fetch_live_amocrm_candidates_respects_skip_live(monkeypatch):
    monkeypatch.setenv("SKIP_LIVE", "1")
    assert await frog_scheduler._fetch_live_amocrm_candidates() == []


@pytest.mark.asyncio
async def test_crm_dashboard_excludes_demo_tasks_and_fake_500(monkeypatch):
    import src.api.routes.crm_dashboard as crm_dashboard

    class _SeqCursor:
        def __init__(self, rows):
            self._rows = rows

        def __await__(self):
            async def _self():
                return self

            return _self().__await__()

        async def fetchall(self):
            return self._rows

        async def fetchone(self):
            return self._rows[0] if self._rows else None

    class _SeqConn:
        def execute(self, query, params=None):
            if "FROM users" in query:
                if "COUNT(*)" in query and "WHERE" not in query:
                    return _SeqCursor([(10,)])
                return _SeqCursor([(2,)])
            if "FROM tasks" in query:
                return _SeqCursor([
                    ("Sotuvchilar uchun qo'llanma yozish", "", "Pending"),
                    ("Dastur xatolarini tuzatish", "", "Done"),
                    ("Atlas shartnoma", "Haqiqiy ish", "Pending"),
                    ("Titan dizayn", "Haqiqiy ish", "Completed"),
                ])
            return _SeqCursor([])

    class _SeqDb:
        async def get_connection(self):
            return _SeqConn()

    monkeypatch.setattr(crm_dashboard.api_state, "db_instance", _SeqDb())
    monkeypatch.setattr(crm_dashboard.api_state, "amocrm_instance", object())

    res = await crm_dashboard.crm_dashboard(principal=SimpleNamespace())
    assert res["leads"]["total"] == 10
    assert res["tasks"]["pending"] == 1
    assert res["tasks"]["completed_today"] == 1
    assert res["pipeline_stages"][0]["count"] == 10
    assert res["pipeline_stages"][0]["value"] == 0


@pytest.mark.asyncio
async def test_system_dashboard_frog_signal_ignores_demo_tasks(monkeypatch):
    import src.api.routes.system_dashboard as system_dashboard

    class _CursorSync:
        def __init__(self, rows):
            self._rows = rows

        async def fetchall(self):
            return self._rows

    class _ConnSync:
        async def execute(self, query, params=None):
            return _CursorSync([
                ("Buyurtmachi A bilan uchrashuv", ""),
                ("Sotuvchilar uchun qo'llanma yozish", ""),
            ])

    class _DbSync:
        async def get_connection(self):
            return _ConnSync()

    monkeypatch.setattr(system_dashboard.api_state, "db_instance", _DbSync())
    monkeypatch.setattr(system_dashboard.api_state, "amocrm_instance", None)

    sig_warn = await system_dashboard._check_frog_signal()
    assert sig_warn["status"] == "warning"
    assert "/task" in (sig_warn["action"] or "")
    assert "/frog" not in (sig_warn["action"] or "")

    monkeypatch.setattr(system_dashboard.api_state, "amocrm_instance", object())
    sig_ok = await system_dashboard._check_frog_signal()
    assert sig_ok["status"] == "healthy"
    assert "amoCRM" in sig_ok["message"]


@pytest.mark.asyncio
async def test_archive_demo_tasks_and_preview_brief(monkeypatch):
    class _CleanConn:
        def __init__(self):
            self.rows = [
                (1, "Sotuvchilar uchun qo'llanma yozish", "", "High", 500),
                (2, "Buyurtmachi A bilan uchrashuv", "", "High", 1500),
                (3, "Atlas brendbook tasdiqlash", "Haqiqiy loyiha", "High", 900),
            ]
            self.updates = []
            self.committed = False

        async def execute(self, query, params=None):
            if "FROM tasks WHERE COALESCE" in query:
                return _Cursor([(r[0], r[1], r[2]) for r in self.rows])
            if "FROM tasks WHERE status='Pending'" in query:
                archived = {p[0] for q, p in self.updates if "Archived" in q and p}
                return _Cursor([r for r in self.rows if r[0] not in archived])
            self.updates.append((query, params))
            return _Cursor([])

        async def commit(self):
            self.committed = True

    conn = _CleanConn()
    archived_count = await frog_scheduler.archive_demo_tasks(conn)
    assert archived_count == 2
    assert conn.committed is True
    assert {p[0] for _, p in conn.updates} == {1, 2}

    monkeypatch.setattr(
        frog_scheduler,
        "get_db",
        lambda: SimpleNamespace(get_connection=lambda: _async_value(conn)),
    )
    monkeypatch.setattr(
        frog_scheduler,
        "FrogAgent",
        lambda: SimpleNamespace(
            identify_frog=lambda _tasks: _async_value(
                SimpleNamespace(most_important_task_id=3)
            )
        ),
    )

    msg, selected = await frog_scheduler.preview_daily_frog_brief()
    assert selected is not None and selected["id"] == 3
    assert msg is not None and "Atlas brendbook tasdiqlash" in msg
    assert "$900" in msg
