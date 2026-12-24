"""Tayyor lid: kim oladi, ishxona sharti, Moizvonki tasdigʻi."""
import sqlite3
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.handlers import ready_lead_claim
from src.services.core.attendance import auto_presence
from src.services.core.crm import team_roster
from src.services.core.leads import assignment, ready_leads

PHONE = "+998901234567"
SELLERS = {
    key: SimpleNamespace(slug=slug, name=name, role=role, moizvonki_emails=(f"{slug}@x.uz",))
    for slug, name, role, tg in (
        ("sigmona", "Sigmona A", "seller", 1), ("tetamura", "Tetamura B", "seller", 2), ("pm", "Pm", "pm", 3),
        ("boss", "Boss C", "admin", 4))
    for key in (slug, tg)
}


class Pool:
    def __init__(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row

    async def execute(self, query, params=None):
        return [dict(r) for r in self.conn.execute(query, params or []).fetchall()]

    async def commit(self):
        self.conn.commit()


@pytest.fixture
async def env(monkeypatch):
    out = SimpleNamespace(
        pool=Pool(), api=MagicMock(return_value={"message_id": 50}), calls=MagicMock(return_value=[]),
        owner=AsyncMock(return_value=True), office=AsyncMock(return_value=True))
    monkeypatch.setattr(team_roster, "find_staff", SELLERS.get)
    monkeypatch.setattr(ready_leads, "_bot_api", out.api)
    monkeypatch.setattr(ready_leads, "_fetch_calls", out.calls)
    monkeypatch.setattr(ready_leads, "_save_owner", out.owner)
    monkeypatch.setattr(ready_leads, "in_office", out.office)
    monkeypatch.setattr("src.services.core.leads.seller_availability.refusal", AsyncMock(return_value=None))
    out.add = lambda: ready_leads.add_ready_lead(
        out.pool, client_id="u1", name="<Ali>", phone=PHONE, details="DM: raqamim 90 123 45 67", amo_id=77)
    assert await out.add()
    await ready_leads._announce(out.pool)
    return out


def row(env):
    return dict(env.pool.conn.execute("SELECT * FROM ready_leads").fetchone())


def rewind(env, seconds):
    env.pool.conn.execute("UPDATE ready_leads SET claimed_at = claimed_at - ?", [seconds])


def call(env, slug="sigmona", after=60, **changes):
    return {"direction": 1, "user_account": f"{slug}@x.uz", "client_number": "998901234567",
            "start_time": row(env)["claimed_at"] + after, "answered": 0, **changes}


async def test_card_is_sent_once_and_hides_phone(env):
    assert not await env.add()
    await ready_leads._announce(env.pool)
    env.api.assert_called_once()
    text = env.api.call_args[0][1]["text"]
    assert "Kim oladi?" in text and "&lt;Ali&gt;" in text
    assert "1234567" not in text and "123 45 67" not in text


async def test_failed_send_is_retried(env):
    env.pool.conn.execute("UPDATE ready_leads SET message_id = NULL")
    env.api.return_value = None
    await ready_leads._announce(env.pool)
    assert row(env)["message_id"] is None
    env.api.return_value = {"message_id": 51}
    await ready_leads._announce(env.pool)
    assert row(env)["message_id"] == 51


async def test_only_seller_in_office_takes_once(env):
    assert "faqat sotuvchi" in await ready_leads.take(env.pool, 1, 3)
    env.office.return_value = False
    assert "Ishxonada emassiz" in await ready_leads.take(env.pool, 1, 1)
    assert row(env)["state"] == "open"
    env.office.return_value = True
    assert PHONE in await ready_leads.take(env.pool, 1, 1)
    assert "allaqachon" in await ready_leads.take(env.pool, 1, 2)
    assert row(env)["staff_slug"] == "sigmona"
    env.owner.assert_not_awaited()  # masʼul faqat qoʻngʻiroqdan keyin


async def test_unanswered_outgoing_call_confirms(env):
    await ready_leads.take(env.pool, 1, 1)
    env.calls.return_value = [call(env)]
    await ready_leads.check_calls(env.pool)
    assert row(env)["state"] == "called"
    env.owner.assert_awaited_once()


@pytest.mark.parametrize("bad", [
    {"direction": 0}, {"user_account": "tetamura@x.uz"}, {"client_number": "998900000000"},
    {"after": -600}, {"after": 420},
])
async def test_wrong_call_returns_lead_to_group(env, bad):
    await ready_leads.take(env.pool, 1, 1)
    rewind(env, 601)
    env.calls.return_value = [call(env, **bad)]
    await ready_leads.check_calls(env.pool)
    assert row(env)["state"] == "open"
    assert PHONE not in env.api.call_args[0][1]["text"]
    await ready_leads._announce(env.pool)
    assert "qaytgan lid" in env.api.call_args[0][1]["text"]
    env.owner.assert_not_awaited()


async def test_not_returned_early_or_when_moizvonki_is_down(env):
    await ready_leads.take(env.pool, 1, 1)
    rewind(env, 400)
    await ready_leads.check_calls(env.pool)
    assert row(env)["state"] == "claimed"
    rewind(env, 1000)
    env.calls.return_value = None
    await ready_leads.check_calls(env.pool)
    assert row(env)["state"] == "claimed"


async def test_late_record_restores_lead_unless_taken(env):
    await ready_leads.take(env.pool, 1, 1)
    rewind(env, 700)
    proof = call(env)
    await ready_leads.check_calls(env.pool)
    env.calls.return_value = [proof]
    await ready_leads.check_calls(env.pool)
    assert (row(env)["state"], row(env)["staff_slug"]) == ("called", "sigmona")


async def test_late_record_does_not_steal_from_next_seller(env):
    await ready_leads.take(env.pool, 1, 1)
    rewind(env, 700)
    proof = call(env)
    await ready_leads.check_calls(env.pool)
    await ready_leads.take(env.pool, 1, 2)
    env.calls.return_value = [proof, call(env, "sigmona")]
    await ready_leads.check_calls(env.pool)
    assert (row(env)["state"], row(env)["staff_slug"]) == ("claimed", "tetamura")


async def test_office_needs_checkin_and_not_outside(monkeypatch):
    pool, duty = Pool(), AsyncMock(return_value=[{"employee_id": 9, "telegram_id": 1}])
    monkeypatch.setattr(assignment.LeadAssigner, "on_duty", duty)
    assert await ready_leads.in_office(pool, 1)
    assert not await ready_leads.in_office(pool, 2)
    await auto_presence.init_tables(pool)
    pool.conn.execute("INSERT INTO attendance_auto_state (employee_id, inside, last_seen) VALUES (9, 0, ?)",
                      [int(time.time())])
    assert not await ready_leads.in_office(pool, 1)
    pool.conn.execute("UPDATE attendance_auto_state SET last_seen = last_seen - 172800")
    assert await ready_leads.in_office(pool, 1)  # eski signal hisobga olinmaydi


async def test_staff_reply_with_phone_creates_ready_lead(monkeypatch):
    from src.services.core.instagram import lead_qualifier

    card = ("📱 INSTAGRAM SJ-01: hali tayyor lid emas\n━━━\n👤 Foydalanuvchi: ali.uz\n🆔 ID: 1789\n"
            "💬 Xabar: Brand\n\n🤖 Oisha Javobi:\nSalom")
    add = AsyncMock(return_value=True)
    monkeypatch.setattr(ready_leads, "add_ready_lead", add)
    monkeypatch.setattr(lead_qualifier, "sync_lead_to_amocrm", AsyncMock(return_value=77))
    message = SimpleNamespace(
        text="90 123 45 67 qahvaxona", caption=None, reply=AsyncMock(),
        reply_to_message=SimpleNamespace(text=card, caption=None, from_user=SimpleNamespace(is_bot=True)))
    await ready_lead_claim.submit_phone(message)
    got = add.await_args.kwargs
    assert (got["client_id"], got["name"], got["phone"], got["amo_id"]) == ("1789", "ali.uz", PHONE, 77)
    message.reply_to_message.from_user.is_bot = False
    assert ready_lead_claim.parse_source_card(message) is None


def test_source_card_matches_real_notify_text(monkeypatch):
    """notify_crm matni oʻzgarsa, javob ishlovchisi jim buzilmasin."""
    import html
    import re

    from src.services.core import instagram_agent

    sent = {}
    monkeypatch.setattr(instagram_agent.requests, "post",
                        lambda url, **kw: sent.update(kw.get("json") or kw.get("data") or {}) or MagicMock(status_code=200))
    monkeypatch.setattr(instagram_agent.settings, "CRM_GROUP_ID", -100, raising=False)
    monkeypatch.setattr(instagram_agent.settings, "BOT_TOKEN", MagicMock(), raising=False)
    instagram_agent.notify_crm("Instagram SJ-01", "ali", "1789", "Brand", "Salom")
    plain = html.unescape(re.sub(r"<[^>]+>", "", sent["text"]))
    found = ready_lead_claim._SOURCE_CARD.search(plain)
    assert found and (found["name"], found["id"], found["text"]) == ("ali", "1789", "Brand")


async def test_owner_can_take_to_test_the_flow(env):
    assert PHONE in await ready_leads.take(env.pool, 1, 4)
    assert row(env)["staff_slug"] == "boss"
