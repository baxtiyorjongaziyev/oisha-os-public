"""Synthetic Telegram approval → in-memory Airtable → verified link. No network calls."""
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.services.core.finance import income_projects as ip
from src.services.core.finance import income_source as source
from src.services.core.finance import payment_card, payment_confirm, payment_record
from src.services.core.finance import price_store as store
from src.services.core.finance import project_creation_store as creator
from src.services.core.finance.receipts import draft, flow, ledger

GROUP = -1009000001002
SALES = -1009000001003
OFFICER = 7100000006
NOW = datetime(2026, 12, 17, 12)
TX, PID, SELLER = ("rec" + letter * 14 for letter in "ABC")
CARD = ("#kirim #NBU\n📅 Sana: 17.12.2026\n💵 Summa (soʻm): 1.500 000\n"
        "👤 Mijoz /PERSON Loyiha:Namuna\nXizmat:Moshina dizayn\n🧾 Toʻlov turi: click\n🙋 Sotuvchi: Sotuvchi")
LABELS = {
    payment_record.TX_NAME: "Tranzaksiya", payment_record.TX_TYPE: "Turi", payment_record.TX_AMOUNT: "Summa",
    payment_record.TX_DATE: "Sana", payment_record.TX_NOTE: "Izoh", payment_record.TX_AI_MARK: "AI belgisi",
    payment_record.TX_CURRENCY: "Valyuta", payment_record.TX_CATEGORY: "Kategoriya", payment_record.TX_SELLER: "Sotuvchi",
}


class State:
    def __init__(self):
        self.values = {}
        self.claims = set()

    async def get_state(self, key):
        return self.values.get(key)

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
    rows, projects, db = {}, [], State()
    monkeypatch.setattr(ip.settings, "HISOBCHI_FINANCE_GROUP_ID", GROUP)
    monkeypatch.setattr(source.settings, "CRM_SALES_REPORT_GROUP_ID", SALES)
    person = SimpleNamespace(name="Sotuvchi Namuna", aliases=(), tg_username=None, active=True,
                             role="seller", airtable_record_id=SELLER)
    monkeypatch.setattr(source, "get_active_staff", lambda **kw: [person])
    monkeypatch.setattr(ip, "destination", lambda: (GROUP, OFFICER))
    monkeypatch.setattr(ip, "open_incomes", AsyncMock(side_effect=lambda _: list(rows.values())))
    monkeypatch.setattr(ip, "read_income", AsyncMock(side_effect=lambda rid: rows[rid]))
    monkeypatch.setattr(ip, "send_question", AsyncMock(return_value=456))
    monkeypatch.setattr(store, "catalogue", AsyncMock(return_value=projects))
    monkeypatch.setattr(creator, "airtable_request_headers", dict)
    monkeypatch.setattr(payment_record, "_links", AsyncMock(return_value=(None, SELLER)))
    monkeypatch.setattr(payment_record.cbu_exchange_rate, "usd_rate_on", lambda day: None)

    def link(tx, pid):
        rows[tx]["fields"]["Loyiha"] = [pid]

    def create(url, *, json):
        fields = json["fields"]
        assert set(fields) == {store.NAME, store.SERVICES, store.SELLER, store.TXS}
        projects.append({"id": PID, "fields": fields})
        link(fields[store.TXS][0], PID)
        return SimpleNamespace(status_code=200, is_success=True, json=lambda: {"id": PID})

    client = AsyncMock()
    client.__aenter__.return_value = client
    client.post.side_effect = create
    monkeypatch.setattr(creator.httpx, "AsyncClient", lambda **kw: client)
    monkeypatch.setattr(ip, "link_only", AsyncMock(side_effect=link))
    return SimpleNamespace(rows=rows, projects=projects, db=db, post=client.post, person=person)


async def register(env, text=CARD, sales=False, tx=TX, mid=17):
    group = SALES if sales else GROUP
    link = payment_confirm.message_link(group, mid)
    state = {"status": "done", "record_id": tx, "by": "operator"}
    if sales:
        data = payment_card.parse_request(text, NOW.date())
        fields = await payment_record.build_fields(data, "nbu", "operator", link, "stamp")
        key = payment_confirm.state_key(group, mid)
        state["request"] = data
    else:
        data = draft.build("Kirim", text, None, NOW.date())
        fields = await ledger.build_fields(data, "nbu", "operator", link, "stamp")
        key = flow.state_key(group, mid)
        state["draft"] = data
    env.db.values[key] = state
    row = {LABELS[k]: v for k, v in fields.items() if k in LABELS}
    env.rows[tx] = {"id": tx, "fields": row}
    return state, row


def reply(text):
    prompt = SimpleNamespace(from_user=SimpleNamespace(id=42), text=ip.send_question.await_args.args[1])
    return SimpleNamespace(text=text, reply_to_message=prompt, reply=AsyncMock(), chat=SimpleNamespace(id=GROUP),
                           from_user=SimpleNamespace(id=OFFICER), bot=SimpleNamespace(id=42))


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [{}, {"records": None}, {"records": {}}])
async def test_malformed_catalogue_is_not_an_empty_base(monkeypatch, payload):
    import requests

    from src import config

    monkeypatch.setattr(config, "AIRTABLE_API_KEY", "synthetic")
    monkeypatch.setattr(config, "AIRTABLE_BASE_ID", "synthetic")
    response = SimpleNamespace(status_code=200, json=lambda: payload)
    monkeypatch.setattr(requests, "get", lambda *a, **kw: response)
    with pytest.raises(RuntimeError, match="Incomplete"):
        await store.catalogue()


@pytest.mark.asyncio
async def test_scheduled_receipt_and_sales_card_share_one_project(env):
    _, first = await register(env)
    _, second = await register(env, CARD.replace("#kirim #NBU", "💰 TOʻLOV TASDIQLASH").replace("1.500", "100"),
                               sales=True, tx="rec" + "D" * 14)
    await ip.scan(NOW.replace(hour=1), env.db)
    assert first["Loyiha"] == second["Loyiha"] == [PID]
    assert env.projects[0]["fields"][store.NAME] == "Namuna — Car wrap"
    await ip.scan(NOW, env.db)
    env.post.assert_awaited_once()
    ip.link_only.assert_awaited_once()
    ip.send_question.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["status", "record_id", "note", "source", "seller", "amount", "changed",
                                    "category", "marker", "duty", "inactive", "second seller"])
async def test_inconsistent_evidence_asks_once_instead_of_opening(env, change):
    state, row = await register(env)
    if change in {"status", "record_id"}:
        state[change] = "other"
    elif change == "note":
        row["Izoh"] = row["Izoh"].replace("Namuna", "Other")
    elif change == "source":
        row["Izoh"] = row["Izoh"].replace("/17", "/19")
    elif change == "seller":
        row["Sotuvchi"] = ["rec" + "E" * 14]
    elif change == "amount":
        row["Summa"] += 1
    elif change == "changed":
        state["draft"]["client"] = "Other"
    elif change == "category":
        state["draft"]["category_fixed"] = True
    elif change == "marker":
        row.pop("AI belgisi")
    elif change == "duty":
        row["Bizniki emas (boj / reklama)"] = row["Summa"]
    elif change == "inactive":
        env.person.active = False
    else:
        await register(env, CARD + "\nSotuvchi: Other")
    await ip.scan(NOW, env.db)
    await ip.scan(NOW, env.db)
    env.post.assert_not_awaited()
    ip.send_question.assert_awaited_once()
    assert "Yangi |" in ip.send_question.await_args.args[1]


@pytest.mark.asyncio
@pytest.mark.parametrize("extra", ["Loyiha nomi (yangi): Boshqa", "Ish turi: Patent",
                                   "Sotuvchi (boshqa): Sotuvchi", "Summa: 1 500 000",
                                   "Patentlash", "Izoh: dizayn emas, Patent"])
async def test_overlapping_card_labels_never_create_a_different_project(env, extra):
    await register(env, CARD + "\n" + extra)
    await ip.scan(NOW, env.db)
    env.post.assert_not_awaited()
    ip.send_question.assert_awaited_once()


@pytest.mark.asyncio
async def test_only_officer_can_complete_an_incomplete_card(env):
    _, row = await register(env, CARD.replace("Xizmat:Moshina dizayn", ""))
    await ip.scan(NOW, env.db)
    msg = reply("Yangi | Namuna | Logotip | Sotuvchi")
    msg.from_user.id = OFFICER + 1
    await ip.answer(msg, env.db)
    await ip.answer(reply("Yangi | Namuna | Logo | Wrong"), env.db)
    await ip.answer(reply("Yangi | Namuna | Click | Sotuvchi"), env.db)
    env.post.assert_not_awaited()
    msg.from_user.id = OFFICER
    await ip.answer(msg, env.db)
    assert row["Loyiha"] == [PID] and "bogʻlandi" in msg.reply.await_args.args[0]
    await ip.answer(msg, env.db)
    env.post.assert_awaited_once()
    ip.link_only.assert_not_awaited()


@pytest.mark.asyncio
async def test_answer_after_other_link_never_creates(env):
    _, row = await register(env, CARD.replace("Xizmat:Moshina dizayn", ""))
    await ip.scan(NOW, env.db)
    row["Loyiha"] = ["rec" + "D" * 14]
    await ip.answer(reply("Yangi | Namuna | Logo | Sotuvchi"), env.db)
    env.post.assert_not_awaited()
    ip.link_only.assert_not_awaited()


@pytest.mark.asyncio
async def test_catalogue_conflict_never_creates_or_picks_at_random(env):
    await register(env)
    for letter in "EF":
        env.projects.append({"id": "rec" + letter * 14, "fields": {
            store.NAME: "Namuna — Car wrap", store.SERVICES: ["Car wrap"], store.SELLER: [SELLER]}})
    await ip.scan(NOW, env.db)
    ip.send_question.assert_awaited_once()
    await ip.answer(reply("Yangi | Namuna | Car wrap | Sotuvchi"), env.db)
    env.post.assert_not_awaited()
    ip.link_only.assert_not_awaited()
