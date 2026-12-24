"""scripts/prod/userbot_qayta_ulash.py uchun testlar (Telegram'ga ulanmaydi)."""

from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path
from types import SimpleNamespace

_PATH = Path(__file__).resolve().parents[1] / "scripts" / "prod" / "userbot_qayta_ulash.py"
_spec = importlib.util.spec_from_file_location("userbot_qayta_ulash", _PATH)
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)  # type: ignore[union-attr]


def test_replace_env_value_replaces_and_keeps_other_lines():
    text = "# izoh\nAPI_ID=1\nUSERBOT_SESSION_STRING=eski\nAPI_HASH=h\n"
    out = mod.replace_env_value(text, "USERBOT_SESSION_STRING", "yangi")
    assert out == "# izoh\nAPI_ID=1\nUSERBOT_SESSION_STRING=yangi\nAPI_HASH=h\n"


def test_replace_env_value_appends_when_missing_and_drops_duplicates():
    assert mod.replace_env_value("A=1", "K", "v") == "A=1\nK=v\n"
    dup = "K=eski1\nB=2\nexport K=eski2\n"
    assert mod.replace_env_value(dup, "K", "v") == "K=v\nB=2\n"


def test_save_session_everywhere_writes_private_files(tmp_path, assert_private_file):
    env = tmp_path / ".env"
    env.write_text("API_ID=1\nUSERBOT_SESSION_STRING=eski\n", encoding="utf-8")
    sess = tmp_path / "data" / "userbot_session_string.txt"
    seen = []

    result = mod.save_session_everywhere(
        "S" * 60, env_path=env, session_file=sess, db_saver=seen.append
    )

    assert result == {"db": True, "file": True, "env": True}
    assert seen == ["S" * 60]
    assert sess.read_text(encoding="utf-8") == "S" * 60
    assert f"USERBOT_SESSION_STRING={'S' * 60}" in env.read_text(encoding="utf-8")
    assert "API_ID=1" in env.read_text(encoding="utf-8")
    for p in (env, sess):
        assert_private_file(p)


def test_save_session_everywhere_reports_db_failure(tmp_path, capsys):
    def boom(_value):
        raise RuntimeError("db yoq")

    result = mod.save_session_everywhere(
        "S" * 60,
        env_path=tmp_path / ".env",
        session_file=tmp_path / "s.txt",
        db_saver=boom,
    )
    assert result["db"] is False and result["file"] and result["env"]
    assert "S" * 60 not in capsys.readouterr().out


class _FakeClient:
    def __init__(self, errors):
        self.errors = list(errors)
        self.calls = []

    async def send_code_request(self, phone):
        return SimpleNamespace(phone_code_hash="h")

    async def sign_in(self, **kwargs):
        self.calls.append(kwargs)
        if self.errors:
            raise self.errors.pop(0)


def test_login_retries_wrong_code_then_succeeds():
    from telethon.errors import PhoneCodeInvalidError

    client = _FakeClient([PhoneCodeInvalidError(request=None)])
    codes = iter(["111", "12 345"])
    ok = asyncio.run(mod.login(client, "+998", ask_code=lambda _p: next(codes)))
    assert ok is True
    assert client.calls[-1]["code"] == "12345"


def test_login_asks_password_when_2fa_enabled():
    from telethon.errors import SessionPasswordNeededError

    client = _FakeClient([SessionPasswordNeededError(request=None)])
    ok = asyncio.run(
        mod.login(client, "+998", ask_code=lambda _p: "1", ask_password=lambda _p: "pw")
    )
    assert ok is True
    assert client.calls[-1] == {"password": "pw"}


def test_login_stops_on_expired_code():
    from telethon.errors import PhoneCodeExpiredError

    client = _FakeClient([PhoneCodeExpiredError(request=None)])
    assert asyncio.run(mod.login(client, "+998", ask_code=lambda _p: "1")) is False


def test_main_refuses_without_terminal(monkeypatch):
    monkeypatch.setattr(mod.sys.stdin, "isatty", lambda: False, raising=False)
    assert asyncio.run(mod.main()) == 2

