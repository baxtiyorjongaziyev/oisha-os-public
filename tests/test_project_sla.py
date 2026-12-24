"""Synthetic cases only."""
import asyncio
import sqlite3
from datetime import datetime

import pytest

from scripts import project_sla as s


@pytest.fixture(autouse=True)
def synthetic_routes(monkeypatch):
    monkeypatch.setattr(s, "ROUTES", {"sample": (-999, "Demo", "Test")})


def test_group_requires_verified_identity():
    rid, (chat, title, name) = next(iter(s.ROUTES.items()))
    assert s.route(rid, {s.NAME: name}, {chat: title}) == chat
    assert not s.route(rid, {s.NAME: "other"}, {chat: title})
    assert not s.route(rid, {s.NAME: name}, {chat: "renamed"})
    assert not s.route("unknown", {s.NAME: name}, {chat: title})


def test_weekend():
    start = datetime(2026, 12, 18, 17, 40, tzinfo=s.TZ)
    end = datetime(2026, 12, 21, 9, 40, tzinfo=s.TZ)
    assert s.work_minutes(start, end) == 60
    assert not s.due(datetime(2026, 12, 19, 10, tzinfo=s.TZ))


def test_pending_never_resends():
    calls = []
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE sends(id TEXT PRIMARY KEY, state TEXT)")

    async def call(name, **args):
        calls.append(name)
        if name == "send_message":
            return "pending_approval"
        if len(calls) == 2:
            return ""
        return "ID: 4 | Test | Date: 2026-12-17 20:00:00+00:00 | Message: test"

    assert not asyncio.run(s.deliver(db, call, 1, "a", "test", True))[0]
    assert asyncio.run(s.deliver(db, call, 1, "a", "test", True))[0] == "2026-12-18"
    assert calls.count("send_message") == 1


def test_closed_hours_and_missing_target():
    f = {s.BODY: "test", s.CONTROL: "test"}
    patch = asyncio.run(s.report(None, None, None, "x", f, None, None))
    assert s.LAST not in patch and s.READY not in patch


def test_tracker_only_repeats_verified_group_report():
    rid, (chat, _, _) = next(iter(s.ROUTES.items()))
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE sends(id TEXT PRIMARY KEY, state TEXT)")
    db.execute("CREATE TABLE reports(rid TEXT, chat INTEGER, day TEXT, body TEXT)")
    db.execute("INSERT INTO reports VALUES (?,?,?,?)", (rid, chat, "2026-12-17", "approved test"))
    sent = []

    async def call(name, **args):
        if name == "send_message":
            sent.append(args)
        return "pending_approval"

    history = "ID: 8 | Test | Date: 2026-12-17 20:00:00+00:00 | Message: /holat"
    now = datetime(2026, 12, 18, 1, 5, tzinfo=s.TZ)
    for target in (chat + 1, chat, chat):
        asyncio.run(s.tracker(db, call, rid, target, history, now))
    assert len(sent) == 1 and sent[0]["chat_id"] == chat
    assert "approved test" in sent[0]["message"]


def test_incomplete_page_never_returns_partial_list():
    class Api:
        def _table_url(self, table):
            return table

        def _request(self, method, table, params):
            if params.get("offset"):
                raise TimeoutError
            return self

        def raise_for_status(self):
            pass

        def json(self):
            return {"records": [{"id": "test", "fields": {}}], "offset": "next"}

    with pytest.raises(TimeoutError):
        s.rows(Api(), "test", ["test"])
