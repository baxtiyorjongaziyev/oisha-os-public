"""Synthetic ledger and finance chat. No Telegram or Airtable traffic."""
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.services.core.finance import income_projects as ip
from src.services.core.finance import payment_record as pr
from src.services.core.finance import project_match as pm
from src.services.core.finance.receipts import ledger

TX = "recAAAAAAAAAAAAAA"
PID = "recBBBBBBBBBBBBBB"
GROUP, ACCOUNTANT = -1009000001002, 7100000006
NOW = datetime(2026, 12, 18, 11, 5)
PROJECT = {"id": PID, "fields": {pm.NAME: "Namuna — Logo", pm.SERVICES: ["Logo"], ip.CODE: "PRJ-125"}}


class State:
    def __init__(self):
        self.values = {}
        self.claims = set()

    async def get_state(self, key, default=None):
        return self.values.get(key, default)

    async def set_state(self, key, value):
        self.values[key] = value

    async def claim_job_run(self, job, key):
        if (job, key) in self.claims:
            return False
        self.claims.add((job, key))
        return True

    async def release_job_run(self, job, key):
        self.claims.discard((job, key))


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setattr(ip.settings, "HISOBCHI_FINANCE_GROUP_ID", GROUP)
    fields = {"Turi": "Kirim", "Tranzaksiya": "Kirim - Namuna & Co", "Valyuta": "USD",
              "Summa": 55, "Sana": "2026-12-17", "Izoh": "Mijoz: Namuna"}
    row = {"id": TX, "fields": fields}
    db = State()
    send = AsyncMock(return_value=321)
    monkeypatch.setattr(ip, "destination", lambda: (GROUP, ACCOUNTANT))
    monkeypatch.setattr(ip, "send_question", send)
    monkeypatch.setattr(ip, "read_income", AsyncMock(return_value=row))
    monkeypatch.setattr(ip, "open_incomes", AsyncMock(return_value=[row]))
    monkeypatch.setattr(ip, "projects", AsyncMock(return_value=[PROJECT]))
    patch = AsyncMock(side_effect=lambda tx, project: fields.update({"Loyiha": [project]}))
    monkeypatch.setattr(ip, "link_only", patch)
    prompt = SimpleNamespace(message_id=321, from_user=SimpleNamespace(id=42), text=ip._question(row, ACCOUNTANT))
    msg = SimpleNamespace(chat=SimpleNamespace(id=GROUP), from_user=SimpleNamespace(id=ACCOUNTANT),
                          bot=SimpleNamespace(id=42), reply_to_message=prompt, text="PRJ-125", reply=AsyncMock())
    return SimpleNamespace(db=db, fields=fields, row=row, send=send, patch=patch, msg=msg)


@pytest.mark.asyncio
async def test_both_entry_paths_receive_service_and_never_choose_another_product(monkeypatch):
    monkeypatch.setattr(pr, "_airtable_list", AsyncMock(return_value=[PROJECT]))
    monkeypatch.setattr(pr.team_directory, "load_team", AsyncMock(return_value=[]))
    info = dict(client="Namuna", service="Patent", date="2026-12-18", currency="UZS", amount=60000,
                category=["Patent", "category"], text="", caption="", kind="Kirim", purpose="Namuna")
    for service, expected in [("Patent", None), ("Logotip", [PID])]:
        info["service"] = service
        for build in (ledger.build_fields, pr.build_fields):
            monkeypatch.setattr(pr.cbu_exchange_rate, "usd_rate_on", lambda d: 12345)
            assert (await build(info, "nbu", "operator", "link", "stamp")).get(pr.TX_PROJECT) == expected


@pytest.mark.asyncio
async def test_ask_once_in_finance_only_then_read_back(env):
    await ip.scan(NOW, env.db)
    await ip.scan(NOW, env.db)
    env.send.assert_awaited_once()
    assert "&amp;" in env.send.await_args.args[-1] and "55 USD" in env.send.await_args.args[-1]
    assert await ip.is_answer(env.msg, env.db)
    await ip.answer(env.msg, env.db)
    env.patch.assert_awaited_once_with(TX, PID)
    assert ip.read_income.await_count >= 2
    assert "bogʻlandi" in env.msg.reply.await_args.args[0]
    await ip.answer(env.msg, env.db)
    env.patch.assert_awaited_once()


@pytest.mark.asyncio
async def test_only_authorized_direct_replies(env):
    await ip.scan(NOW, env.db)
    for actor, chat, bot in [(1, GROUP, 42), (ACCOUNTANT, -1, 42), (ACCOUNTANT, GROUP, 99)]:
        env.msg.from_user.id, env.msg.chat.id, env.msg.reply_to_message.from_user.id = actor, chat, bot
        assert not await ip.is_answer(env.msg, env.db)
        await ip.answer(env.msg, env.db)
    env.msg.reply_to_message.from_user.id = 42
    env.msg.reply_to_message.forward_origin = object()
    assert not await ip.is_answer(env.msg, env.db)
    env.msg.reply_to_message.forward_origin = None
    env.msg.reply_to_message.text = "Other question"
    assert not await ip.is_answer(env.msg, env.db)
    env.patch.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [{"Turi": "Chiqim"}, {"Loyiha": ["other"]}, {"Summa": 123},
                                     {"Valyuta": "UZS"}, {"Izoh": "changed"}, {"Holat": "Bekor qilingan"}])
async def test_stale_prompt_cannot_update_a_different_payment(env, change):
    await ip.scan(NOW, env.db)
    env.fields.update(change)
    await ip.answer(env.msg, env.db)
    env.patch.assert_not_awaited()


@pytest.mark.asyncio
async def test_unknown_and_ambiguous_answers_stay_open(env):
    await ip.scan(NOW, env.db)
    env.msg.text = "ha"
    await ip.answer(env.msg, env.db)
    env.msg.text = "Namuna - Logo"
    ip.projects.return_value = [PROJECT, {**PROJECT, "id": "recCCCCCCCCCCCCCC"}]
    await ip.answer(env.msg, env.db)
    env.patch.assert_not_awaited()
    ip.projects.return_value = [PROJECT]
    await ip.answer(env.msg, env.db)
    env.patch.assert_awaited_once_with(TX, PID)


@pytest.mark.asyncio
async def test_no_success_if_write_not_visible(env):
    await ip.scan(NOW, env.db)
    env.patch.side_effect = None
    await ip.answer(env.msg, env.db)
    assert "✅" not in env.msg.reply.await_args.args[0]
    assert await ip.is_answer(env.msg, env.db)


@pytest.mark.asyncio
async def test_delivery_failure_retries_and_quiet_hours(env):
    await ip.scan(NOW.replace(hour=0), env.db)
    env.send.assert_not_awaited()
    env.send.side_effect = [RuntimeError("offline"), 321]
    await ip.scan(NOW, env.db)
    await ip.scan(NOW, env.db)
    assert env.send.await_count == 2
    assert await ip.is_answer(env.msg, env.db)


@pytest.mark.asyncio
async def test_uncertain_telegram_timeout_does_not_repeat_every_scan(env, monkeypatch):
    clock = [1000]
    monkeypatch.setattr(ip, "time", lambda: clock[0])
    env.send.side_effect = [TimeoutError(), 321]
    await ip.scan(NOW, env.db)
    clock[0] += 600
    await ip.scan(NOW, env.db)
    env.send.assert_awaited_once()
    assert await ip.is_answer(env.msg, env.db)
    clock[0] += 3600
    await ip.scan(NOW, env.db)
    assert env.send.await_count == 2


@pytest.mark.asyncio
async def test_transient_state_failure_does_not_send_twice(env):
    save = env.db.set_state
    attempts = []

    async def fail_once(key, value):
        attempts.append(key)
        if len(attempts) == 1:
            raise RuntimeError("busy")
        await save(key, value)

    env.db.set_state = fail_once
    await ip.scan(NOW, env.db)
    env.send.assert_not_awaited()
    await ip.scan(NOW, env.db)
    assert await ip.is_answer(env.msg, env.db)
    env.send.assert_awaited_once()


@pytest.mark.asyncio
async def test_reply_state_is_durable_before_delivery(env):
    save = env.db.set_state

    async def deliver(group, text):
        env.msg.reply_to_message.text = text
        env.db.set_state = AsyncMock(side_effect=RuntimeError("offline"))
        return 321

    env.send.side_effect = deliver
    await ip.scan(NOW, env.db)
    env.db.set_state = save
    await ip.scan(NOW, env.db)
    env.send.assert_awaited_once()
    await ip.answer(env.msg, env.db)
    env.patch.assert_awaited_once_with(TX, PID)


def test_only_an_active_finance_officer_can_be_selected(monkeypatch):
    member = SimpleNamespace(active=True, role="finance", tg_user_id=ACCOUNTANT)
    monkeypatch.setattr(ip, "get_active_staff", lambda **kwargs: [member])
    monkeypatch.setenv("MOLIYACHI_TELEGRAM_ID", str(ACCOUNTANT))
    assert ip.destination()[1] == ACCOUNTANT
    member.active = False
    assert ip.destination()[1] == 0
    member.active, member.role = True, "designer"
    assert ip.destination()[1] == 0


@pytest.mark.asyncio
async def test_only_patch_the_project(monkeypatch):
    client = AsyncMock()
    client.__aenter__.return_value = client
    client.patch.return_value = SimpleNamespace(raise_for_status=lambda: None)
    monkeypatch.setattr(ip.httpx, "AsyncClient", lambda **kwargs: client)
    monkeypatch.setattr(ip, "airtable_request_headers", lambda: {})
    await ip.link_only(TX, PID)
    assert client.patch.await_args.args[0].endswith(f"/{pr.TX_TABLE}/{TX}")
    assert client.patch.await_args.kwargs["json"] == {"fields": {pr.TX_PROJECT: [PID]}}
    with pytest.raises(ValueError):
        await ip.link_only("invalid", PID)
    client.patch.assert_awaited_once()


@pytest.mark.asyncio
async def test_scan_skips_already_linked_and_non_income(env):
    ip.open_incomes.return_value = [
        {"id": TX, "fields": {**env.fields, "Loyiha": [PID]}},
        {"id": TX, "fields": {**env.fields, "Turi": "Transfer"}},
        {"id": TX, "fields": {**env.fields, "Turi": "Chiqim"}},
        {"id": TX, "fields": {**env.fields, "Holat": {"name": "Bekor qilingan"}}},
    ]
    await ip.scan(NOW, env.db)
    env.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_scan_requests_named_fields_including_optional_status(monkeypatch):
    read = AsyncMock(return_value=[])
    monkeypatch.setattr(pr, "_airtable_list", read)
    await ip.open_incomes(NOW)
    assert read.await_args.kwargs["by_name"]
    assert [k for k, _ in read.await_args.args[1]] == ["filterByFormula"]
