import asyncio
from datetime import datetime

import pytest

from src.services.core import dot_bridge as db


class FakeWS:
    def __init__(self, records):
        self.rows = [list(db.HEADERS)] + [[r.get(h, "") for h in db.HEADERS] for r in records]
        self.writes = []

    def get_all_records(self):
        return [dict(zip(db.HEADERS, r)) for r in self.rows[1:]]

    def update(self, rng, values):
        row = int(rng.split(":")[0][1:])
        self.writes.append((row, values[0][0]))
        self.rows[row - 1][7], self.rows[row - 1][8] = values[0]

    def col_values(self, col):
        return [r[col - 1] for r in self.rows]

    def row_values(self, row):
        return list(self.rows[row - 1])

    def status(self, row):
        return self.rows[row - 1][7]


class FakeBot:
    def __init__(self, fail=False):
        self.calls, self.fail = [], fail

    async def call(self, method, payload):
        if self.fail:
            raise RuntimeError("boom")
        self.calls.append(payload)
        return {}


def _rec(i, menejer="Sigmona", holat="yangi", text="Salom"):
    return {"id": i, "mijoz": "Ali <b>", "amocrm_lead_id": 42, "menejer": menejer,
            "kanal": "telegram", "xabar_matni": text, "holat": holat, "oisha_izoh": ""}


DAY = datetime(2026, 12, 6, 12, 0)
SIGMONA_ID = 111


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("DOT_BRIDGE_ENABLED", "1")
    monkeypatch.setenv("OWNER_ID", "999")
    import src.services.core.crm.team_roster as tr

    class S:
        tg_user_id = SIGMONA_ID

    monkeypatch.setattr(tr, "find_staff", lambda k: S() if k == "sigmona" else None)


def run(c):
    return asyncio.run(c)


def test_dispatch_sends_only_new_rows():
    ws = FakeWS([_rec("a"), _rec("b", holat="tasdiqlandi"), _rec("c", menejer="Tetamura")])
    bot = FakeBot()
    assert run(db.poll_and_dispatch(ws=ws, bot=bot, now=DAY)) == 2
    assert [p["message_thread_id"] for p in bot.calls] == [2976, 122]
    assert "&lt;b&gt;" in bot.calls[0]["text"]
    assert ws.status(2) == db.STATUS_SENT and ws.status(4) == db.STATUS_SENT
    assert run(db.poll_and_dispatch(ws=ws, bot=bot, now=DAY)) == 0  # dublikat yoʻq


def test_send_failure_reverts_to_new():
    ws = FakeWS([_rec("a")])
    assert run(db.poll_and_dispatch(ws=ws, bot=FakeBot(fail=True), now=DAY)) == 0
    assert ws.status(2) == db.STATUS_NEW


def test_unknown_manager_not_sent():
    ws = FakeWS([_rec("a", menejer="Boshqa")])
    bot = FakeBot()
    assert run(db.poll_and_dispatch(ws=ws, bot=bot, now=DAY)) == 0
    assert bot.calls == [] and ws.status(2) == db.STATUS_NEW


def test_disabled_and_quiet_hours(monkeypatch):
    ws, bot = FakeWS([_rec("a")]), FakeBot()
    monkeypatch.setenv("DOT_BRIDGE_ENABLED", "0")
    assert run(db.poll_and_dispatch(ws=ws, bot=bot, now=DAY)) == 0
    monkeypatch.setenv("DOT_BRIDGE_ENABLED", "1")
    assert run(db.poll_and_dispatch(ws=ws, bot=bot, now=datetime(2026, 12, 6, 23, 30))) == 0
    assert bot.calls == []


def test_decision_rules():
    ws = FakeWS([_rec("a", holat=db.STATUS_SENT), _rec("b", holat=db.STATUS_SENT)])
    assert run(db.apply_decision("a", True, "X", 555, ws=ws)) == "forbidden"
    assert run(db.apply_decision("a", True, "Sigmona", SIGMONA_ID, ws=ws)) == "ok"
    assert ws.status(2) == db.STATUS_APPROVED
    assert run(db.apply_decision("a", False, "Sigmona", SIGMONA_ID, ws=ws)) == "already"
    assert run(db.apply_decision("b", False, "Owner", 999, ws=ws)) == "ok"
    assert ws.status(3) == db.STATUS_REJECTED
    assert run(db.apply_decision("zzz", False, "x", 999, ws=ws)) == "not_found"


def test_card_truncated_and_keyboard():
    card = db.build_card(_rec("a", text="x" * 5000))
    assert len(card) < 4096
    kb = db.build_keyboard("abc")["inline_keyboard"][0]
    assert [b["callback_data"] for b in kb] == ["dotok:abc", "dotno:abc"]


def test_header_check():
    db.check_headers(db.HEADERS)
    with pytest.raises(RuntimeError):
        db.check_headers(["id", "mijoz"])


def test_admin_callback_handler_ignores_dot_buttons_for_non_admin():
    """Menejer (admin emas) Dot tugmasini bossa, admin handler "Kirish rad etildi" demasligi kerak."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock

    from src.services.core.admin_bot import handlers_callbacks as mod

    registered = []
    bot = SimpleNamespace(
        bot_client=SimpleNamespace(on=lambda _ev: (lambda fn: registered.append(fn) or fn)),
        access_manager=SimpleNamespace(is_admin=MagicMock(return_value=False)),
    )
    mod.register_callback_handlers(bot)
    event = SimpleNamespace(data=b"dotok:42", sender_id=111, answer=AsyncMock())
    asyncio.run(registered[0](event))
    event.answer.assert_not_called()
