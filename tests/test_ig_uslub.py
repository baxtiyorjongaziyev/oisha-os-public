import asyncio
import sqlite3
from datetime import datetime, timezone
from unittest.mock import AsyncMock, Mock

import pytest

from src.services.core.instagram import follow_gate, uslub


def test_keyword():
    for text in ("USLUB", " uslub! ", "Услуб", "UsLuB 🔥"):
        assert follow_gate.any_keyword(text)
    for text in ("uslubim", "uslub kerak emas", "@uslub", "#uslub", "firma uslubi", ""):
        assert not uslub.matches(text)
    assert len(uslub.CHECKLIST) < 640
    assert all(f"{i}. " in uslub.CHECKLIST for i in range(1, 6))


@pytest.mark.asyncio
async def test_direct_only_once(tmp_path, monkeypatch):
    monkeypatch.setenv("OISHA_IG_FLOW_DB_PATH", str(tmp_path / "test.db"))
    post = Mock(return_value=True)
    monkeypatch.setattr(follow_gate, "_post", post)
    monkeypatch.setattr(follow_gate, "is_following", Mock(return_value=True))
    monkeypatch.setattr(uslub, "START", datetime(2020, 1, 1, tzinfo=timezone.utc))

    def run(cid, ts=None):
        return follow_gate.try_comment(
            "https://www.instagram.com/reel/example/", comment_id=cid, comment_text="USLUB",
            commenter_id="123", commenter_name="example", access_token="test", timestamp=ts,
        )

    assert await run("0", "2019-12-10T01:01:01+0000") == "held"
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S%z")
    response = Mock(ok=True)
    response.json.return_value = {}
    monkeypatch.setattr(uslub.requests, "get", Mock(return_value=response))
    assert await run("0") == "held"
    post.assert_not_called()
    post.return_value = False
    for _ in range(3):
        assert await run("0", now) == "failed"
    assert await run("0", now) == "held"
    post.reset_mock()
    post.return_value = True
    assert uslub.store.claim_comment("uslub:v1:123", 0)
    uslub.store.finish_comment("uslub:v1:123", False)
    response.json.return_value = {"timestamp": now}
    assert await run("1") == "sent"
    assert await asyncio.gather(run("1", now), run("2", now)) == ["held", "held"]
    post.assert_called_once_with({"comment_id": "1"}, {"text": uslub.CHECKLIST}, "test", "uslub")
    assert follow_gate.store.get_session("123") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("status,prompt", [(False, uslub.FOLLOW), (None, uslub.UNKNOWN)])
@pytest.mark.parametrize("legacy", [True, False])
async def test_confirm_requires_live_follow(tmp_path, monkeypatch, status, prompt, legacy):
    monkeypatch.setenv("OISHA_IG_FLOW_DB_PATH", str(tmp_path / "test.db"))
    if legacy:
        with sqlite3.connect(tmp_path / "test.db") as db:
            db.execute("CREATE TABLE ig_flow_comments (comment_id TEXT PRIMARY KEY, flow_id INTEGER, created_at REAL)")
            db.execute("INSERT INTO ig_flow_comments VALUES ('old', 0, 1)")
        assert uslub.store.claim_comment("old", 0) == 0
        assert uslub.store.claim_comment("new", 0) == 1
        with sqlite3.connect(tmp_path / "test.db") as db:
            assert dict(db.execute("SELECT comment_id,status FROM ig_flow_comments")) == {"old": "sent", "new": "pending"}
    monkeypatch.setattr(uslub, "START", datetime(2020, 1, 1, tzinfo=timezone.utc))
    check, post, send = Mock(return_value=status), Mock(return_value=True), AsyncMock(return_value=True)
    monkeypatch.setattr(follow_gate, "is_following", check)
    monkeypatch.setattr(follow_gate, "_post", post)
    monkeypatch.setattr(follow_gate, "_send", send)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S%z")

    async def comment(cid):
        return await follow_gate.try_comment(
            None, comment_id=cid, comment_text="USLUB", commenter_id="123",
            commenter_name="demo", access_token="test", timestamp=now,
        )

    assert await comment("1") == "sent"
    assert await comment("1") == "held"
    post.assert_called_once_with({"comment_id": "1"}, {"text": prompt}, "test", "uslub")
    assert not await follow_gate.handle_message("456", "uslub", "test")
    assert not await follow_gate.handle_message("123", "salom", "test")
    assert await follow_gate.handle_message("123", "Obuna bo'ldim", "test")
    assert send.await_args.args[1] == {"text": prompt}
    check.return_value = True
    send.return_value = False
    for _ in range(3):
        assert await follow_gate.handle_message("123", "USLUB", "test")
    send.return_value = True
    assert await follow_gate.handle_message("123", "Obuna boʻldim!", "test")
    assert send.await_args.args[1] == {"text": uslub.CHECKLIST}
    assert await comment("2") == "held"
    assert send.await_count == 5
    assert check.call_count == 6
