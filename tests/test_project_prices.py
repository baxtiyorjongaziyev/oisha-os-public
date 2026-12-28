"""Synthetic Telegram and ledger only."""
from datetime import UTC, datetime
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock

import pytest

from src.services.core.finance import price_store as store
from src.services.core.finance import project_prices as pp

NOW = datetime(2026, 12, 20, 10, tzinfo=UTC)
CHAT, USER = -1009000001002, 7100000006
ROW = "recAAAAAAAAAAAAAA"


class State:
    def __init__(self):
        self.states = {}
        self.claims = set()

    async def get_state(self, key):
        return self.states.get(key)

    async def set_state(self, key, state):
        self.states[key] = state

    async def claim_job_run(self, key, stamp):
        if (key, stamp) in self.claims:
            return False
        self.claims.add((key, stamp))
        return True


@pytest.fixture
def env(monkeypatch):
    row = {"id": ROW, "fields": {store.CODE: "PRJ-120", store.NAME: "Namuna & Co — Logo", store.SERVICES: ["Logo"]}}
    db = State()
    monkeypatch.setattr(pp.settings, "HISOBCHI_FINANCE_GROUP_ID", CHAT)
    monkeypatch.setattr(pp.income, "destination", lambda: (CHAT, USER))
    read = AsyncMock(return_value=[row])
    monkeypatch.setattr(store, "catalogue", read)
    patch = AsyncMock(return_value="saved")
    monkeypatch.setattr(store, "apply_price", patch)
    search = AsyncMock(return_value=({USER: ""}, []))
    monkeypatch.setattr(pp.evidence, "telegram", search)
    prompt = Obj(from_user=Obj(id=9), text="", message_id=35)
    message = Obj(reply_to_message=prompt, chat=Obj(id=CHAT), message_id=36, from_user=Obj(id=USER), bot=Obj(id=9),
                  text="400 USD", reply=AsyncMock())

    async def deliver(chat, text):
        assert chat == CHAT
        prompt.text = text
        return prompt.message_id

    send = AsyncMock(side_effect=deliver)
    monkeypatch.setattr(pp.income, "send_question", send)
    return Obj(row=row, db=db, send=send, search=search, patch=patch, prompt=prompt, message=message, read=read)


def declaration(text):
    return pp.evidence.Evidence(CHAT, 14, USER, NOW, text)


@pytest.mark.asyncio
async def test_exact_declaration_auto_writes_only_once_and_records_source(env):
    env.search.return_value = ({USER: ""}, [declaration("PRJ-120\nKelishilgan narx: 730 USD")])
    await pp.scan(NOW, env.db)
    await pp.scan(NOW, env.db)
    env.send.assert_not_awaited()
    env.patch.assert_awaited_once()
    assert env.patch.await_args.args == (ROW, store.snapshot(env.row), 730, "USD")
    state = next(iter(env.db.states.values()))
    assert (state["source_chat"], state["source_message"], state["status"]) == (CHAT, 14, "saved")


@pytest.mark.asyncio
async def test_no_telegram_access_needed_for_existing_price_including_zero(env):
    for price in [0, 150]:
        env.row["fields"][store.PRICE] = price
        await pp.scan(NOW, env.db)
    env.search.assert_not_awaited()
    env.send.assert_not_awaited()
    env.patch.assert_not_awaited()


@pytest.mark.asyncio
async def test_transfer_is_not_a_price_ask_once_then_accept_only_officer_reply(env):
    env.search.return_value = ({USER: ""}, [declaration("PRJ-120\nKirim: $400")])
    await pp.scan(NOW.replace(hour=0), env.db)
    env.send.assert_not_awaited()
    await pp.scan(NOW, env.db)
    await pp.scan(NOW, env.db)
    env.send.assert_awaited_once()
    assert "PRJ-120" in env.prompt.text and "Namuna &amp; Co" in env.prompt.text
    assert await pp.is_answer(env.message, env.db)
    for bad in ["$400 avans", "400", "Jami narx: $400?", "toʻliq", "PRJ-555 kelishilgan narx: 100 USD"]:
        env.message.text = bad
        await pp.answer(env.message, env.db)
    env.patch.assert_not_awaited()
    env.message.text = "1 200 000 soʻm"
    await pp.answer(env.message, env.db)
    assert "✅" in env.message.reply.await_args.args[0]
    await pp.answer(env.message, env.db)
    env.patch.assert_awaited_once()
    assert env.patch.await_args.args == (ROW, store.snapshot(env.row), 1200000, "UZS")


@pytest.mark.asyncio
@pytest.mark.parametrize("target,name,value", [
    ("message", "forward_origin", object()), ("prompt", "forward_origin", object()),
    ("message", "chat", Obj(id=-9)), ("message", "from_user", Obj(id=888)),
    ("prompt", "from_user", Obj(id=8)), ("prompt", "message_id", 41), ("prompt", "text", "Other"),
])
async def test_wrong_person_forward_and_wrong_question_never_write(env, target, name, value):
    await pp.scan(NOW, env.db)
    setattr(getattr(env, target), name, value)
    assert not await pp.is_answer(env.message, env.db)
    await pp.answer(env.message, env.db)
    env.patch.assert_not_awaited()


@pytest.mark.asyncio
async def test_prompt_state_is_recoverable_after_ambiguous_delivery(env):
    send = env.send.side_effect

    async def timeout(chat, text):
        await send(chat, text)
        raise TimeoutError()

    env.send.side_effect = timeout
    await pp.scan(NOW, env.db)
    await pp.scan(NOW, env.db)
    env.send.assert_awaited_once()
    assert await pp.is_answer(env.message, env.db)
    await pp.answer(env.message, env.db)
    env.patch.assert_awaited_once()


@pytest.mark.asyncio
async def test_stale_reply_does_not_report_success(env):
    await pp.scan(NOW, env.db)
    env.patch.return_value = "stale"
    await pp.answer(env.message, env.db)
    assert "✅" not in env.message.reply.await_args.args[0]
    assert not await pp.is_answer(env.message, env.db)


@pytest.mark.asyncio
async def test_temporary_rate_error_retries_the_confirmed_amount(env):
    await pp.scan(NOW, env.db)
    env.patch.side_effect = ["retry", "saved"]
    await pp.answer(env.message, env.db)
    assert "✅" not in env.message.reply.await_args.args[0]
    await pp.scan(NOW, env.db)
    assert env.patch.await_count == 2
    assert env.patch.await_args.args == (ROW, store.snapshot(env.row), 400, "USD")
    env.send.assert_awaited_once()


@pytest.mark.asyncio
async def test_conflicting_sources_ask_without_writing(env):
    env.search.return_value = ({USER: ""}, [declaration(f"PRJ-120\nKelishilgan narx: {n} USD") for n in (50, 60)])
    await pp.scan(NOW, env.db)
    env.patch.assert_not_awaited()
    env.send.assert_awaited_once()


@pytest.mark.asyncio
async def test_history_failure_never_uses_partial_records(env):
    env.search.side_effect = TimeoutError()
    await pp.scan(NOW, env.db)
    env.patch.assert_not_awaited()
    env.send.assert_awaited_once()
    env.search.side_effect = None
    env.search.return_value = ({USER: ""}, [declaration("PRJ-120\nKelishilgan narx: 630 USD")])
    await pp.scan(NOW, env.db)
    env.patch.assert_awaited_once()
    assert env.patch.await_args.args == (ROW, store.snapshot(env.row), 630, "USD")
    env.send.assert_awaited_once()
    assert not await pp.is_answer(env.message, env.db)


@pytest.mark.asyncio
@pytest.mark.parametrize("correction", ["Yangi kelishilgan narx: 950 USD", "Narx bekor", "xato boʻldi"])
async def test_correction_cannot_leave_an_old_price_as_the_only_candidate(env, correction):
    env.search.return_value = ({USER: ""}, [
        declaration("PRJ-120\nKelishilgan narx: 400 USD"), declaration(f"PRJ-120\n{correction}"),
    ])
    await pp.scan(NOW, env.db)
    env.patch.assert_not_awaited()
    env.send.assert_awaited_once()


@pytest.mark.asyncio
async def test_reply_to_a_wrong_total_vetoes_it_even_without_a_code(env):
    correction = pp.evidence.Evidence(CHAT, 15, USER, NOW, "Xato yozilibdi", reply_to=14)
    env.search.return_value = ({USER: ""}, [
        declaration("PRJ-120\nKelishilgan narx: 400 USD"), correction,
    ])
    await pp.scan(NOW, env.db)
    env.patch.assert_not_awaited()
    env.send.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("auto", [False, True])
@pytest.mark.parametrize("changed", [{}, {store.PRICE: 999}, {store.RATE: 9876}, {store.CURRENCY: "UZS"}])
async def test_reconcile_applied_patch_after_readback_timeout(env, auto, changed):
    async def applied(rid, signature, amount, currency, *, before_patch):
        await before_patch(12345)
        env.row["fields"].update({store.PRICE: amount, store.CURRENCY: currency, store.RATE: 12345})
        return "retry"

    env.patch.side_effect = applied
    if auto:
        env.search.return_value = ({USER: ""}, [declaration("PRJ-120\nKelishilgan narx: 400 USD")])
    await pp.scan(NOW, env.db)
    if not auto:
        await pp.answer(env.message, env.db)
        assert "✅" not in env.message.reply.await_args.args[0]
    proof = env.db.states[pp._UNVERIFIED][ROW]
    env.row["fields"].update(changed)
    await pp.scan(NOW, env.db)
    assert env.db.states[pp._key(proof["ref"])]["status"] == ("conflict" if changed else "saved")
    assert not env.db.states[pp._UNVERIFIED]
    env.patch.assert_awaited_once()
