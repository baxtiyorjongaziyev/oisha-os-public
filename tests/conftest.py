"""
Shared pytest fixtures for Oisha-OS.

Most tests assume a throw-away local SQLite DB. The local .env file may set
TURSO_DATABASE_URL + TURSO_AUTH_TOKEN (often a placeholder), which would make
Database.get_connection() try to connect to Turso and fail in CI / local dev.

This conftest isolates every test from that env by forcing aiosqlite fallback.
Tests that specifically exercise Turso paths must opt in via the
`use_turso_env` fixture (to be added when needed).
"""

import os
from contextlib import closing
import asyncio
import socket
import sys
from pathlib import Path

import pytest

from dotenv import load_dotenv

load_dotenv()

# Synthetic staff identities; must be set before any ``src`` import.
os.environ.pop("OISHA_PRIVATE_IDENTITY_JSON", None)
os.environ["OISHA_PRIVATE_IDENTITY_FILE"] = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "fixtures", "private_identity.json"
)
os.environ["TARQATISH_QOIDALARI_FILE"] = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "fixtures", "tarqatish_qoidalari.json"
)

os.environ["OISHA_MOOD_GIF"] = "0"  # holat GIFʼi testlarda oʻchiq; test_oisha_mood oʻzi yoqadi

_real_getaddrinfo = socket.getaddrinfo


def _getaddrinfo_without_telegram(host, *args, **kwargs):
    """.env dagi haqiqiy BOT_TOKEN bilan test guruhga xabar yubormasin (2026-12-22 hodisasi)."""
    name = host.decode() if isinstance(host, bytes) else str(host or "")
    if name.rstrip(".").lower() == "api.telegram.org":
        raise socket.gaierror("api.telegram.org testlarda yopilgan")
    return _real_getaddrinfo(host, *args, **kwargs)


socket.getaddrinfo = _getaddrinfo_without_telegram


@pytest.fixture(scope="session", autouse=True)
def _close_shared_database():
    """Tests using the DB singleton must release its SQLite worker at shutdown."""
    yield
    db_module = sys.modules.get("src.db")
    database = getattr(db_module, "db", None)
    if database is not None:
        asyncio.run(database.close())
        db_module.db = None


@pytest.fixture(autouse=True)
def _no_real_attendance_messages(monkeypatch):
    """Davomat keldi/ketdi xabarlari testlarda haqiqiy Telegram'ga ketmasin (.env yuklangan)."""
    monkeypatch.setenv("ATTENDANCE_EVENT_NOTIFY", "0")
    monkeypatch.setenv("ATTENDANCE_DAILY_SUMMARY", "0")


@pytest.fixture(autouse=True)
def _no_paid_instagram_model(monkeypatch):
    """Pulli model faqat uni ataylab yoqqan sinovda chaqiriladi (.env yuklangan)."""
    monkeypatch.setenv("INSTAGRAM_CLAUDE_BACKUP", "0")


@pytest.fixture(autouse=True)
def _isolated_lesson_ledger(tmp_path, monkeypatch):
    """Tests must never write the shared runtime ledger (data/lessons.jsonl)."""
    from src.services.core import lessons_ledger

    monkeypatch.setattr(lessons_ledger, "RUNTIME_LEDGER", tmp_path / "lessons.jsonl")


@pytest.fixture(autouse=True)
def _force_local_sqlite(monkeypatch):
    """Strip Turso env for every test so Database falls back to aiosqlite."""
    # Clear env (covers subprocess + re-read paths)
    monkeypatch.delenv("TURSO_DATABASE_URL", raising=False)
    monkeypatch.delenv("TURSO_AUTH_TOKEN", raising=False)
    # Settings object is already instantiated on import — patch attributes too
    try:
        from src.settings import settings
        monkeypatch.setattr(settings, "TURSO_DATABASE_URL", None, raising=False)
        monkeypatch.setattr(settings, "TURSO_AUTH_TOKEN", None, raising=False)
    except Exception:
        pass
    yield


@pytest.fixture(autouse=True)
def _isolated_observation_inbox(tmp_path, monkeypatch):
    """Tests must never write the shared observation inbox (data/observations.jsonl)."""
    from src.services.core.systematizer import observations

    monkeypatch.setattr(observations, "OBS_PATH", tmp_path / "observations.jsonl")


@pytest.fixture(autouse=True)
def _reset_gemini_model_quota_cooldowns():
    """Keep process-level Gemini cooldown state isolated between tests."""
    from src.services.utils.gemini_fallback import reset_model_quota_cooldowns

    reset_model_quota_cooldowns()
    yield
    reset_model_quota_cooldowns()


@pytest.fixture(autouse=True)
def _reset_api_state_db_instance():
    """api_state.db_instance is a module-level global. Some routes
    (src/api/routes/amocrm_integration.py's _get_db_instance) lazily create a
    real Database() and assign it here as a side effect the first time
    they're hit, and any test that patches it with a bare MagicMock leaves
    that behind too — so whichever test runs next inherits either a stray
    real DB or a non-async mock instead of the None it expects, and any
    `await db_instance.something()` blows up with 'MagicMock can't be used
    in an await expression'."""
    from src.api.routes.state import api_state

    original = api_state.db_instance
    yield
    api_state.db_instance = original


@pytest.fixture(autouse=True)
def _reset_agent_runtime_context():
    """agent_runtime._runtime_context is a module-level global that leaks
    across the whole pytest session otherwise — e.g. GitHub Actions runners
    have SYSTEMD_EXEC_PID set, so the first test to resolve it pins
    runtime_source to "vm_service" for every test that runs afterward,
    regardless of what that test is actually exercising."""
    from src.services.core.agent_runtime import reset_runtime_context

    reset_runtime_context()
    yield
    reset_runtime_context()


def pytest_collection_modifyitems(config, items):
    """Server workflows live in the private control repository, so their tests run there."""
    root = Path(__file__).resolve().parents[1]
    if (root / ".github" / "workflows" / "hetzner-deploy.yml").exists():
        return
    listed = set((root / "tests" / "control_repo_tests.list").read_text(encoding="utf-8").split())
    skip = pytest.mark.skip(reason="tests a workflow of the private control repository")
    for item in items:
        path, _, name = item.nodeid.partition("::")
        if path in listed or f"{path}::{name.split('[')[0]}" in listed:
            item.add_marker(skip)


def pytest_sessionfinish(session, exitstatus):
    """Store the pytest exit status code on the config object for unconfigure."""
    session.config._pytest_exitstatus = int(exitstatus)


def pytest_unconfigure(config):
    """Ensure pytest process exits cleanly on CI without hanging indefinitely
    on non-daemon background threads or unclosed event loop portals left behind
    by async tests (e.g. Starlette TestClient / AnyIO BlockingPortal).
    """
    import os
    if os.environ.get("GITHUB_ACTIONS") == "true" or os.environ.get("FORCE_PYTEST_EXIT") == "1":
        import sys
        sys.stdout.flush()
        sys.stderr.flush()
        code = getattr(config, "_pytest_exitstatus", 0)
        os._exit(code)



@pytest.fixture(autouse=True)
def _isolated_ig_flow_db(tmp_path, monkeypatch):
    """Instagram obuna-darvoza oqimlari testda repo `data/` ga yozilmasin."""
    if "OISHA_IG_FLOW_DB_PATH" not in os.environ:
        monkeypatch.setenv("OISHA_IG_FLOW_DB_PATH", str(tmp_path / "ig_flows.db"))


@pytest.fixture
def assert_private_file():
    def check(path):
        if os.name != "nt":
            import stat

            assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
            return
        import win32api
        import win32con
        import win32file
        import win32security as security

        with closing(security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)) as token:
            user = security.GetTokenInformation(token, security.TokenUser)[0]
        sd = security.GetFileSecurity(str(path), security.DACL_SECURITY_INFORMATION)
        assert sd.GetSecurityDescriptorControl()[0] & security.SE_DACL_PROTECTED
        acl = sd.GetSecurityDescriptorDacl()
        assert acl.GetAceCount() == 1
        header, mask, sid = acl.GetAce(0)
        assert header == (security.ACCESS_ALLOWED_ACE_TYPE, 0)
        assert sid == user and mask == win32file.FILE_ALL_ACCESS

    return check


@pytest.fixture
async def isolated_agent_db(tmp_path, monkeypatch, _force_local_sqlite):
    """Allow the model call, but keep synthetic conversations out of integrations."""
    from unittest.mock import AsyncMock, MagicMock
    from src.controllers import message_controller as mc
    from src.database import Database

    monkeypatch.chdir(tmp_path)
    crm = MagicMock()
    crm.get_user_context = AsyncMock(return_value="Synthetic customer")
    monkeypatch.setattr(mc, "CRMService", lambda: crm)
    monkeypatch.setattr(mc, "GoogleService", MagicMock())
    monkeypatch.setattr(mc.AgentToolExecutor, "execute", AsyncMock(return_value="Test only"))
    db = Database(str(tmp_path / "agent.db"))
    try:
        await db.init_db()
        assert db.get_backend_name() == "sqlite"
        yield db
    finally:
        await db.close()
