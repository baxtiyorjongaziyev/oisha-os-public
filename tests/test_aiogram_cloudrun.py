from dataclasses import dataclass
from pathlib import Path

from fastapi.testclient import TestClient
from pydantic import SecretStr

from src.aiogram_cloudrun import AiogramCloudRuntime, create_app
from src.settings import settings


class _Head:
    def __init__(self):
        self.started = False
        self.stopped = False
        self.received = []

    async def start(self):
        self.started = True

    async def stop(self):
        self.stopped = True

    async def receive(self, payload):
        self.received.append(payload)
        return {"ok": True, "duplicate": False, "update_id": payload["update_id"]}

    def health(self):
        return {
            "status": "ok",
            "head": "aiogram_bot_token",
            "ingress": "webhook",
            "userbot_enabled": False,
            "webhook_registered": True,
        }


class _Database:
    def __init__(self):
        self.closed = False

    async def close(self):
        self.closed = True


def test_cloudrun_webhook_enforces_secret_and_owns_lifecycle(monkeypatch):
    head = _Head()
    database = _Database()

    async def runtime_factory():
        return AiogramCloudRuntime(head=head, database=database)

    monkeypatch.setattr(settings, "TELEGRAM_WEBHOOK_SECRET", SecretStr("secret-value"))
    app = create_app(runtime_factory=runtime_factory)

    with TestClient(app) as client:
        assert head.started is True
        assert client.get("/healthz").json()["userbot_enabled"] is False
        assert client.post("/telegram/webhook", json={"update_id": 10}).status_code == 403
        response = client.post(
            "/telegram/webhook",
            headers={"X-Telegram-Bot-Api-Secret-Token": "secret-value"},
            json={"update_id": 10},
        )
        assert response.status_code == 200
        assert response.json()["update_id"] == 10

    assert head.stopped is True
    assert database.closed is True


def test_cloudrun_artifacts_exclude_userbot_secrets():
    root = Path(__file__).resolve().parents[1]
    app_text = (root / "src" / "aiogram_cloudrun.py").read_text(encoding="utf-8")
    docker_text = (root / "deploy" / "cloud-run-aiogram.Dockerfile").read_text(
        encoding="utf-8"
    )
    deploy_text = (root / "scripts" / "deploy_aiogram_cloudrun.ps1").read_text(
        encoding="utf-8"
    )

    assert "settings.USERBOT_SESSION_STRING" not in app_text
    assert "settings.API_HASH" not in app_text
    assert "settings.API_ID" not in app_text
    for text in (docker_text, deploy_text):
        assert "USERBOT_SESSION_STRING" not in text
        assert "API_HASH" not in text
        assert "API_ID" not in text
    assert "--max-instances 1" in deploy_text
    assert "--min-instances 0" in deploy_text
    assert "--concurrency 1" in deploy_text
    assert "OISHA_ALLOW_GCP" in deploy_text


def test_build_runtime_uses_shared_sqlite_without_turso(monkeypatch, tmp_path):
    import asyncio
    import sqlite3
    import sys
    from contextlib import closing
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from src import aiogram_cloudrun as mod
    from src import local_storage

    shared_db = tmp_path / "shared.sqlite"
    with closing(sqlite3.connect(shared_db)) as conn:
        conn.execute("CREATE TABLE probe (id INTEGER PRIMARY KEY)")
        conn.commit()
    monkeypatch.setenv("OISHA_SHARED_SQLITE_PATH", str(shared_db))
    local_storage.configured_path.cache_clear()

    seen_args = []

    class _FakeDB:
        def __init__(self, db_path=None):
            seen_args.append(db_path)

        async def init_instance(self):
            return None

        async def get_today_stats(self):
            return {}

    monkeypatch.setitem(sys.modules, "aiogram", SimpleNamespace(Bot=lambda token: MagicMock(token=token)))
    monkeypatch.setattr(mod, "Database", _FakeDB)
    monkeypatch.setattr(mod, "build_admin_aiogram_dispatcher", lambda **_: MagicMock(resolve_used_update_types=lambda: ["message"]))
    monkeypatch.setattr(mod, "create_hisobchi_engine", lambda **_: MagicMock())
    monkeypatch.setattr(mod, "register_hisobchi_aiogram_callbacks", lambda *a, **k: None)
    monkeypatch.setattr(mod, "AiogramWebhookHead", lambda **kw: MagicMock(**kw))
    monkeypatch.setattr(settings, "BOT_TOKEN", SecretStr("synthetic-token"))
    monkeypatch.setattr(settings, "TELEGRAM_WEBHOOK_SECRET", SecretStr("secret-value"))
    monkeypatch.setattr(settings, "AIOGRAM_WEBHOOK_BASE_URL", "https://example.invalid")
    monkeypatch.setattr(settings, "TURSO_DATABASE_URL", None)
    monkeypatch.setattr(settings, "TURSO_AUTH_TOKEN", None)

    try:
        runtime = asyncio.run(mod.build_runtime())
        assert seen_args == [None]
        assert runtime.database is not None
    finally:
        local_storage.configured_path.cache_clear()
