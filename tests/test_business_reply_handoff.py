"""Kechikkan mijozni sotuvchiga uzatish: navbat, «Men olaman», 5 daqiqa qaytish, murabbiylik."""
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from src.services.core.business_reply import handler, handoff, llm
from tests.test_business_reply import _FakeBot, _message, wired  # noqa: F401

TZ = timezone(timedelta(hours=5))


class _Pool:
    """db_pool oʻrnida: execute(query, params) -> dict qatorlar."""

    def __init__(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row

    async def execute(self, query, params):
        cur = self.conn.execute(query, params)
        rows = cur.fetchall()
        return [dict(r) for r in rows]

    async def commit(self):
        self.conn.commit()


@pytest.fixture
def pool(monkeypatch):
    p = _Pool()
    monkeypatch.setattr(handoff, "_ready", False)

    async def _get_pool():
        return p

    monkeypatch.setattr(handoff, "_pool", _get_pool)
    monkeypatch.setenv("MRJON_HANDOFF_ENABLED", "1")
    return p


@pytest.fixture
def sent(monkeypatch):
    calls = []

    def _api(method, payload):
        calls.append((method, payload))
        return {"message_id": 900 + len(calls)}

    monkeypatch.setattr(handoff, "_bot_api", _api)
    monkeypatch.setattr("src.settings.settings.NEW_LEAD_GROUP_ID", -100, raising=False)
    monkeypatch.setattr("src.settings.settings.NEW_LEAD_TOPIC_ID", None, raising=False)
    return calls


def _at(hour, minute=0):
    return datetime(2026, 12, 15, hour, minute, tzinfo=TZ)


def test_due_time_in_work_hours_is_five_minutes():
    now = _at(18, 4)
    assert handoff.due_time(now) == int(now.timestamp()) + 300


def test_due_time_after_hours_is_five_minutes():
    assert handoff.due_time(_at(19, 30)) == int(_at(19, 35).timestamp())
    assert handoff.due_time(_at(8, 0)) == int(_at(8, 5).timestamp())


@pytest.mark.asyncio
async def test_schedule_once_per_chat(pool):
    first = await handoff.schedule(77, client_name="Darya", username="", client_text="Цена?", reason="x",
                                   lead_ids=[5], now=_at(18, 4))
    second = await handoff.schedule(77, client_name="Darya", username="", client_text="Ещё?", reason="x",
                                    now=_at(18, 5))
    assert first["status"] == "scheduled" and second["status"] == "updated"
    row = await handoff.active_for_chat(77)
    assert row["client_text"] == "Ещё?" and row["lead_id"] == 5


@pytest.mark.asyncio
async def test_owner_reply_within_grace_closes_without_card(pool, sent):
    await handoff.schedule(77, client_name="Darya", username="", client_text="Цена?", reason="x", now=_at(18, 4))
    assert await handoff.on_outgoing_message(77) == "answered"
    assert await handoff.announce_due(now=_at(18, 20)) == 0
    assert sent == []


@pytest.mark.asyncio
async def test_card_posted_with_button_after_grace(pool, sent):
    await handoff.schedule(77, client_name="Darya", username="", client_text="Цена?", reason="x", now=_at(18, 4))
    assert await handoff.announce_due(now=_at(18, 6)) == 0  # 5 daqiqa hali oʻtmagan
    assert await handoff.announce_due(now=_at(18, 10)) == 1
    method, payload = sent[0]
    assert method == "sendMessage" and payload["chat_id"] == -1009000001001
    assert payload["message_thread_id"] == 1020
    assert payload["reply_markup"]["inline_keyboard"][0][0]["text"] == "Kim tez javob beradi?"
    assert payload["reply_markup"]["inline_keyboard"][0][0]["callback_data"].startswith(handoff.TAKE_PREFIX)


@pytest.mark.asyncio
async def test_no_card_for_unidentified_message(pool, sent):
    await handoff.schedule(77, client_name="D", username="", client_text="?", reason="x", now=_at(20, 0))
    assert await handoff.announce_due(now=_at(21, 0)) == 0


async def _open(pool, sent):
    await handoff.schedule(77, client_name="Darya", username="", client_text="Цена?", reason="x", now=_at(12, 0))
    await handoff.announce_due(now=_at(12, 6))
    return await handoff.active_for_chat(77)


def _staff(monkeypatch, role="seller", office=True):
    from src.services.core.crm import team_roster

    member = team_roster.StaffMember(slug="tetamura", name="Tetamura Test", role=role, title="", tg_user_id=11)
    monkeypatch.setattr(team_roster, "find_staff", lambda key: member if key == 11 else None)

    async def _office(_pool, _tg):
        return office

    monkeypatch.setattr("src.services.core.leads.ready_leads.in_office", _office)

    async def _no_coach(*a, **k):
        return None

    monkeypatch.setattr(handoff, "_coach_safely", _no_coach)


@pytest.mark.asyncio
async def test_first_claim_wins_second_is_refused(pool, sent, monkeypatch):
    row = await _open(pool, sent)
    _staff(monkeypatch)
    assert "sizda" in await handoff.take(row["id"], 11)
    assert "allaqachon" in await handoff.take(row["id"], 11)
    assert (await handoff.active_for_chat(77))["state"] == "claimed"


@pytest.mark.asyncio
async def test_non_seller_and_absent_seller_cannot_claim(pool, sent, monkeypatch):
    row = await _open(pool, sent)
    monkeypatch.setattr(handoff, "is_work_time", lambda: True)
    _staff(monkeypatch, office=False)
    assert "Ishxonada" in await handoff.take(row["id"], 11)
    assert "faqat sotuvchi" in await handoff.take(row["id"], 99)


@pytest.mark.asyncio
async def test_silent_seller_loses_client_after_five_minutes(pool, sent, monkeypatch):
    row = await _open(pool, sent)
    _staff(monkeypatch)
    await handoff.take(row["id"], 11)
    await pool.execute("UPDATE biz_handoffs SET claimed_at=claimed_at-400", [])
    assert await handoff.expire_claims() == 1
    assert (await handoff.active_for_chat(77))["state"] == "pending"


@pytest.mark.asyncio
async def test_seller_takes_over_after_three_messages(pool, sent, monkeypatch):
    row = await _open(pool, sent)
    _staff(monkeypatch)
    await handoff.take(row["id"], 11)
    assert await handoff.on_outgoing_message(77) == "seller_reply"
    assert await handoff.expire_claims() == 0
    assert await handoff.on_outgoing_message(77) == "seller_reply"
    assert await handoff.on_outgoing_message(77) == "taken_over"
    assert (await handoff.active_for_chat(77))["state"] == "seller"  # Oisha bu chatga qaytmaydi
    assert await handoff.on_client_message(77, "Спасибо, а договор?") == "seller"


@pytest.mark.asyncio
async def test_expiry_keeps_claim_once_seller_replied(pool, sent, monkeypatch):
    row = await _open(pool, sent)
    _staff(monkeypatch)
    await handoff.take(row["id"], 11)
    await pool.execute("UPDATE biz_handoffs SET claimed_at=claimed_at-400, seller_msgs=1", [])
    assert await handoff.expire_claims() == 0
    assert (await handoff.active_for_chat(77))["state"] == "claimed"


@pytest.mark.asyncio
async def test_only_one_active_record_per_chat(pool):
    await handoff.schedule(77, client_name="D", username="", client_text="a", reason="x", now=_at(12, 0))
    with pytest.raises(sqlite3.IntegrityError):
        await pool.execute(
            "INSERT INTO biz_handoffs (chat_id, state, due_at, created_at) VALUES (77,'pending',0,0)", [])


@pytest.mark.asyncio
async def test_later_live_answer_resolves_pending(pool, sent):
    await handoff.schedule(77, client_name="D", username="", client_text="?", reason="x", now=_at(12, 0))
    assert await handoff.resolve(77) is True
    assert await handoff.active_for_chat(77) is None
    assert await handoff.announce_due(now=_at(12, 30)) == 0


@pytest.mark.asyncio
async def test_personal_contact_is_never_queued(wired, pool, sent, monkeypatch):
    async def _personal(_cid):
        return "shaxsiy papkadagi kontakt"

    monkeypatch.setattr(handler, "_personal_contact_reason", _personal)
    wired["draft"] = llm.Draft(text="Xop.", provider="anthropic")
    bot = _FakeBot()

    await handler.process_business_message(_message("Ukam, uyga kelasanmi?"), client=bot, mode="draft")

    assert await handoff.active_for_chat(77) is None


def test_private_matter_reason_is_excluded():
    assert handler._is_private_matter("javob egaga qoldirildi: oilaviy masala")
    assert not handler._is_private_matter("javob egaga qoldirildi: narx kelishuvi")


@pytest.mark.asyncio
async def test_claimed_chat_is_not_answered_by_oisha(wired, pool, sent, monkeypatch):
    row = await _open(pool, sent)
    _staff(monkeypatch)
    await handoff.take(row["id"], 11)
    wired["draft"] = llm.Draft(text="Нейминг 10 млн.", provider="anthropic")
    bot = _FakeBot()

    result = await handler.process_business_message(_message("А сроки?"), client=bot, mode="live")

    assert result == {"status": "skipped", "reason": "seller_has_chat"}
    assert bot.calls == []


@pytest.mark.asyncio
async def test_live_deferral_queues_client_for_sales_group(wired, pool, sent, monkeypatch):
    monkeypatch.setattr("src.services.api_server.helpers._get_amocrm_instance", lambda: None)
    monkeypatch.setattr(handoff, "is_work_time", lambda now=None: True)
    wired["draft"] = llm.Draft(text="Посчитаю и напишу вам.", provider="anthropic", follow_up="narx")
    bot = _FakeBot()

    result = await handler.process_business_message(_message("Какая стоимость?"), client=bot, mode="live")

    assert result["status"] == "sent"
    row = await handoff.active_for_chat(77)
    assert row["state"] == "pending" and "keyinga qoldirdi" in row["reason"]


@pytest.mark.asyncio
async def test_coach_uses_anthropic_api_first(monkeypatch):
    seen = []

    async def _anthropic(prompt, system):
        seen.append("anthropic")
        return "Holat: narx soʻrayapti.\nYozing: Нейминг 10 млн сум.\nKeyingi qadam: shartnoma taklif qiling."

    async def _router(provider, prompt, system, probe=False):
        seen.append(provider)
        return None

    monkeypatch.delenv("MRJON_COACH_PROVIDERS", raising=False)
    monkeypatch.setattr(llm, "_anthropic", _anthropic)
    monkeypatch.setattr(llm, "_router", _router)
    text = await handoff.coach_text("kontekst", "Цена?")
    assert seen == ["anthropic"] and text.startswith("Holat:")
    assert "claude_max" not in handoff._coach_providers()


@pytest.mark.asyncio
async def test_night_customer_still_gets_five_minutes(pool, sent):
    await handoff.schedule(77, client_name="Example", username="", client_text="Narxi?", reason="x", now=_at(21))
    assert await handoff.announce_due(now=_at(21, 4)) == 0
    assert await handoff.announce_due(now=_at(21, 5)) == 1
    assert await handoff.announce_due(now=_at(21, 6)) == 0


@pytest.mark.asyncio
async def test_bridge_reply_prevents_stale_notification(pool, sent):
    await pool.execute("CREATE TABLE tg_amo_messages(account_key,tg_user_id,direction,created_at)", [])
    await pool.execute("INSERT INTO tg_amo_messages VALUES('owner',77,'tg_out',datetime(?,'unixepoch'))",
                       [int(_at(21, 2).timestamp())])
    await handoff.schedule(77, client_name="Example", username="", client_text="Narxi?", reason="x", now=_at(21))
    assert await handoff.announce_due(now=_at(21, 5)) == 0
    assert not sent


@pytest.mark.asyncio
async def test_first_message_time_controls_deadline_even_if_model_is_silent(wired, pool, sent):
    wired["draft"] = llm.Draft(text="", provider="anthropic", silent=True)
    msg = _message("Logotip narxi qancha?")
    msg["date"] = int(_at(21).timestamp())
    await handler.process_business_message(msg, client=_FakeBot(), mode="draft")
    assert (await handoff.active_for_chat(77))["due_at"] == msg["date"] + 300
    assert await handoff.announce_due(now=_at(21, 5)) == 1


@pytest.mark.asyncio
async def test_private_chat_never_posted_even_with_lead(pool, sent, monkeypatch):
    monkeypatch.setattr(handoff.sales_wait, "is_private_contact", lambda **kw: True)
    await handoff.schedule(77, client_name="Example", username="", client_text="Narxi?",
                           reason="x", lead_ids=[5], now=_at(21))
    assert await handoff.announce_due(now=_at(21, 5)) == 0
    assert not sent


@pytest.mark.asyncio
async def test_followup_and_business_bot_do_not_cancel_customer_wait(pool, sent):
    await pool.execute("CREATE TABLE tg_amo_messages(account_key,tg_user_id,direction,created_at)", [])
    await pool.execute("INSERT INTO tg_amo_messages VALUES('owner',77,'tg_bot_out',datetime(?,'unixepoch'))",
                       [int(_at(21, 2).timestamp())])
    await handoff.schedule(77, client_name="Example", username="", client_text="Narxi?", reason="x", now=_at(21))
    await handoff.on_client_message(77, "?")
    await handoff.schedule(77, client_name="Example", username="", client_text="?", reason="x", now=_at(21, 4))
    assert await handoff.announce_due(now=_at(21, 5)) == 1
    assert "Narxi?" in sent[0][1]["text"]


def test_only_verified_prior_owner_can_be_replaced():
    from src.services.call_analytics.sales_control import PIPELINE_ID, SELLER_FIELD_ID
    from src.services.core.crm.stage_sla import ST_NEW

    lead = {"id": 12, "status_id": ST_NEW, "pipeline_id": PIPELINE_ID,
            "_embedded": {"tags": [{"name": "Sigmona"}]},
            "custom_fields_values": [{"field_id": SELLER_FIELD_ID, "values": [{"value": "Sigmon"}]}]}
    assert handoff.sales_wait.transferable(lead, "sigmona")
    assert not handoff.sales_wait.transferable(lead, None)
    assert not handoff.sales_wait.transferable(lead, "tetamura")
    lead["_embedded"]["tags"].append({"name": "Tetamura"})
    assert not handoff.sales_wait.transferable(lead, "sigmona")
