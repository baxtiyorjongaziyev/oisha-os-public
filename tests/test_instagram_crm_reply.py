"""Instagram Directʼda Oisha suhbatni amoCRM orqali oʻzi olib boradi. Hech qaysi sinov tarmoqqa chiqmaydi."""
import time
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.services.core import instagram_agent
from src.services.core.amocrm_mcp.client import AmoReadError, NoContent
from src.services.core.crm.amocrm_pipeline_config import SALES_PIPELINE_ID, SALES_UNSORTED_STATUS_ID
from src.services.core.instagram import (
    api_helpers, crm_deal, crm_inbox, crm_reply, direct_events, direct_intake, dm_manager, lead_dialog,
)

FIELD, BOT, LEAD, CONTACT = 7001, 8001, 51, 41
TAG = ' [LEAD_DATA: {"service_request": true, "serious": true}]'
ASK = "Logo 8 mln soʻm. Qaysi biznes uchun kerak?"


def deal(number, **extra):
    return {"id": number, "pipeline_id": SALES_PIPELINE_ID, "status_id": 1, "_embedded": {"contacts": [{"id": CONTACT}]}, **extra}


class CRM:
    """Kerakli buyruqlarnigina biladigan soxta amoCRM."""

    def __init__(self):
        self.field, self.runs, self.fail_write, self.fail_run = "", [], False, None
        self.returns = str  # amoCRM maydon matnini qanday qaytaradi
        self.accepted, self.lost = [], []  # voronkaga olingan soʻrovlar va mijozga yetmay qolgan xabarlar
        self.names = {"custom_fields": crm_deal.NAME, "items": crm_deal.NAME}
        self.card = {}  # mijozning kontakt kartasi
        self.lead = deal(LEAD)
        self.deals = {LEAD: self.lead}
        self.amo = MagicMock()

    async def get(self, path, params=None):
        if path == "/api/v4/leads/unsorted":
            return {"_page": 1, "_links": {}, "_embedded": {"unsorted": [{
                "uid": f"uid-{number}", "category": "chats", "pipeline_id": SALES_PIPELINE_ID, "created_at": 1,
                "metadata": {"service": "instagram_business", "origin": {"chat_id": f"suhbat-{number}"}},
                "_embedded": {"leads": [{"id": number}], "contacts": [{"id": CONTACT}]}} for number in self.deals]}}
        if path.endswith("custom_fields"):
            return {"_embedded": {"custom_fields": [{"id": FIELD, "name": self.names["custom_fields"]}]}}
        if path.startswith("/api/v4/contacts/"):
            return {**self.card, "_embedded": {"leads": [{"id": number} for number in self.deals]}}
        lead = self.deals[int(path.rsplit("/", 1)[1])]
        return {**lead, "custom_fields_values": [{"field_id": FIELD, "values": [{"value": self.returns(self.field)}]}]}

    async def write(self, method, path, payload):
        assert method == "PATCH" and path in {f"/api/v4/leads/{number}" for number in self.deals}
        if self.fail_write:
            raise AmoReadError("amoCRM HTTP 500", 500)
        self.field = payload["custom_fields_values"][0]["values"][0]["value"]

    async def accept(self, uid):
        self.accepted.append(uid)
        self.deals[int(uid.removeprefix("uid-"))]["status_id"] = 1

    async def _send(self, fn, path, **kwargs):
        if path == "/api/v4/bots":
            return {"_embedded": {"items": [{"id": BOT, "name": self.names["items"]}, {"id": 1, "name": "Boshqa bot"}]}}
        assert path == f"/api/v4/bots/{BOT}/run" and kwargs["json"]["entity_type"] == "leads"
        assert kwargs["idempotent"] is False
        if self.deals[kwargs["json"]["entity_id"]]["status_id"] == SALES_UNSORTED_STATUS_ID:
            self.lost.append(self.field)  # bot «Неразобранное»ga yoza olmaydi, amoCRM esa xato qaytarmaydi
            return NoContent()
        self.runs.append(self.field)
        if self.fail_run:
            raise self.fail_run
        return NoContent()


@pytest.fixture
def crm(monkeypatch, tmp_path):
    monkeypatch.setenv("OISHA_CHAT_DB_PATH", str(tmp_path / "chat.db"))
    monkeypatch.setenv("CRM_PRIVACY_EXCLUSIONS_PATH", str(tmp_path / "shaxsiy.json"))
    (tmp_path / "shaxsiy.json").write_text('{"chat_ids": ["shaxsiy-chat"]}', encoding="utf-8")
    monkeypatch.setenv("INSTAGRAM_CRM_REPLY", "1")
    monkeypatch.setattr(crm_reply, "_retry_at", {})
    monkeypatch.setattr(crm_deal, "_ids", {})
    monkeypatch.setattr(direct_intake, "sees_replies", True)
    fake = CRM()
    fake.model = AsyncMock(return_value=ASK + TAG)
    fake.team, fake.ready = MagicMock(), MagicMock()
    monkeypatch.setattr(dm_manager, "generate_reply", fake.model)
    monkeypatch.setattr(dm_manager, "notify_lead", fake.ready)
    monkeypatch.setattr(instagram_agent, "post_crm_message", fake.team)
    return fake


def message(text, uid="m1", ago=30, chat="chat-1", side="message", origin="instagram_business", **extra):
    author = {"type": "external", "name": "Ali"} if side == "message" else {"type": "internal"}
    row = {"id": uid, "chat_id": chat, "contact_id": str(CONTACT), "origin": origin, "text": text, "author": author,
           "entity_type": "lead", "entity_id": str(LEAD), "created_at": str(int(time.time()) - ago), **extra}
    crm_inbox.record({side: {"add": [row]}})


def state():
    with crm_inbox._db() as db:
        return [row["state"] for row in db.execute("SELECT state FROM ig_crm_answers ORDER BY at, rowid")]


@pytest.mark.asyncio
async def test_client_is_answered_once_and_delivery_is_confirmed(crm):
    message("Logo kerak, qancha turadi?")
    assert [await crm_reply.run_once(crm) for _ in range(2)] == [1, 0]
    assert crm.runs == [ASK] and state() == ["ketyapti"]
    message(ASK + "\n", uid="out-1", ago=0, side="outgoing_message")
    assert state() == ["yuborildi"]
    message("Kafe uchun", uid="m2", ago=25)
    crm.model.return_value = "Kafengiz nomi bormi?" + TAG
    assert await crm_reply.run_once(crm) == 1
    text, history = crm.model.await_args[0][:2]
    assert text == "Kafe uchun"
    assert history == [{"role": "user", "content": "Logo kerak, qancha turadi?"}, {"role": "assistant", "content": ASK}]
    crm.team.assert_not_called()


@pytest.mark.asyncio
async def test_messages_written_in_a_row_get_one_answer(crm):
    message("Assalomu alaykum", ago=60)
    message("Logo qancha?", uid="m2", ago=5)
    assert await crm_reply.run_once(crm) == 0  # hali yozayotgan boʻlishi mumkin
    message("Tezroq kerak edi", uid="m3", ago=21)
    assert await crm_reply.run_once(crm) == 1
    assert crm.model.await_args[0][0] == "Assalomu alaykum / Logo qancha? / Tezroq kerak edi"


@pytest.mark.asyncio
async def test_new_message_while_the_model_writes_is_not_ignored(crm):
    message("Logo qancha?")

    async def slow(*_):
        message("Yoʻq, patent kerak ekan", uid="m2", ago=22)
        return ASK + TAG

    crm.model.side_effect = slow
    assert await crm_reply.run_once(crm) == 0 and crm.runs == []
    crm.model.side_effect = None
    assert await crm_reply.run_once(crm) == 1
    assert crm.model.await_args[0][0] == "Logo qancha? / Yoʻq, patent kerak ekan"


@pytest.mark.asyncio
@pytest.mark.parametrize("waited,answers", [(300, 0), (1000, 1)])
async def test_person_in_the_chat_goes_first_but_client_is_not_left(crm, waited, answers):
    message("Logo qancha?", ago=waited + 200)
    message("Salom, men Tetamura", uid="out-1", ago=waited + 100, side="outgoing_message")
    message("Qancha boʻladi?", uid="m2", ago=waited)
    assert await crm_reply.run_once(crm) == answers
    if answers:
        assert crm.model.await_args[0][1][-1] == {"role": "assistant", "content": "(hamkasbim yozgan) Salom, men Tetamura"}


@pytest.mark.asyncio
async def test_complaint_goes_to_a_person_with_the_reason(crm):
    message("Ikki oydan beri logoyimni kutyapman")
    crm.model.return_value = 'Uzr. [LEAD_DATA: {"service_request": false, "serious": true, "odam": "shikoyat"}]'
    assert [await crm_reply.run_once(crm) for _ in range(2)] == [0, 0]
    assert crm.runs == [] and crm.team.call_count == 1 and "shikoyat" in crm.team.call_args[0][0]
    assert crm.model.await_count == 1  # odam javobini kutayotgan gap uchun model qayta soʻralmaydi


@pytest.mark.asyncio
async def test_next_answer_waits_until_the_previous_one_is_delivered(crm):
    """Bot matnni maydondan oʻqiydi: oldingisi ketmasdan yozilsa, mijoz birinchi javobni olmay qoladi."""
    message("Logo qancha?")
    await crm_reply.run_once(crm)
    message("Kafe uchun", uid="m2", ago=22)
    assert await crm_reply.run_once(crm) == 0
    message(ASK, uid="out-1", ago=0, side="outgoing_message")
    crm.model.return_value = "Kafengiz nomi bormi?" + TAG
    assert await crm_reply.run_once(crm) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [{"status_id": 142}, {"pipeline_id": 5}])
async def test_client_with_a_finished_or_foreign_deal_is_left_to_the_team(crm, change):
    crm.lead.update(change)
    message("Ishim tayyor boʻldimi?")
    assert await crm_reply.run_once(crm) == 0 and state() == []  # amoCRM yangi bitimni endi ochayotgan boʻlishi mumkin
    message("Bormisiz?", uid="m2", chat="chat-2", ago=2000)
    assert await crm_reply.run_once(crm) == 0 and state() == ["ushlandi"]
    crm.model.assert_not_awaited()
    crm.team.assert_not_called()  # bu mijozning ishi jamoada, har xabariga ogohlantirish kerak emas


@pytest.mark.asyncio
async def test_private_and_other_channel_chats_are_not_even_stored(crm):
    message("Salom", chat="shaxsiy-chat")
    message("Salom", uid="m2", chat="tg", origin="telegram")
    with crm_inbox._db() as db:
        assert db.execute("SELECT COUNT(*) FROM ig_crm_messages").fetchone()[0] == 0


@pytest.mark.asyncio
async def test_trial_mode_answers_only_the_test_chat(crm, monkeypatch):
    monkeypatch.setenv("INSTAGRAM_CRM_REPLY", "test")
    message("Logo qancha?", chat="haqiqiy-mijoz")
    message("Oisha  sinov logo qancha?", uid="m2")
    assert await crm_reply.run_once(crm) == 1
    assert crm.model.await_args[0][0] == "logo qancha?"  # model sinov soʻzini koʻrmaydi
    message(ASK, uid="out-1", ago=0, side="outgoing_message")
    message("oisha sinov", uid="m3", chat="chat-2")
    message("kafe", uid="m4", ago=25)  # suhbat ochilgan, soʻz qayta yozilmaydi
    crm.model.return_value = "Kafengiz nomi bormi?" + TAG
    assert await crm_reply.run_once(crm) == 2
    assert [call[0][0] for call in crm.model.await_args_list[1:]] == ["kafe", "Salom"]


@pytest.mark.asyncio
async def test_phone_is_saved_and_the_seller_gets_a_ready_client(crm, monkeypatch):
    save = AsyncMock(return_value=True)
    monkeypatch.setattr(direct_intake.DirectIntake, "_save", save)
    message("90 123 45 67, ertaga qoʻngʻiroq qiling")
    crm.model.return_value = "Rahmat! Ertaga qoʻngʻiroq qilamiz." + TAG
    assert await crm_reply.run_once(crm) == 1
    assert save.await_args[0][1] == "+998901234567"
    assert crm.ready.call_args[0][1].data["phone"] == "+998901234567" and crm.ready.call_args[0][4] == LEAD
    message("Rahmat", uid="m2", ago=21)
    crm_inbox.unconfirmed(time.time() + 600)
    crm.model.return_value = "Sizga ham rahmat." + TAG
    await crm_reply.run_once(crm)
    assert crm.ready.call_count == 1  # bitta raqam uchun bitta xabar


@pytest.mark.asyncio
async def test_error_before_sending_is_retried_later(crm):
    message("Logo qancha?")
    crm.fail_write = True
    assert await crm_reply.run_once(crm) == 0 and crm.runs == [] and state() == []
    crm.fail_write = False
    assert await crm_reply.run_once(crm) == 0  # 10 daqiqa kutadi
    crm_reply._retry_at.clear()
    assert await crm_reply.run_once(crm) == 1 and crm.runs == [ASK]


@pytest.mark.asyncio
async def test_unclear_sending_is_never_repeated_and_the_team_knows(crm, monkeypatch):
    message("Logo qancha?")
    crm.fail_run = AmoReadError("amoCRM unreachable")
    await crm_reply.run_once(crm)
    crm_reply._retry_at.clear()
    monkeypatch.setattr(crm_reply.time, "time", lambda now=time.time() + 500: now)
    for _ in range(3):
        await crm_reply.run_once(crm)
    assert crm.runs == [ASK] and state() == ["tasdiqsiz"]
    note = crm.team.call_args[0][0]
    assert crm.team.call_count == 1 and "tasdiqlanmadi" in note and "Ali" in note and ASK in note and str(LEAD) in note


@pytest.mark.asyncio
async def test_silent_model_is_asked_again_later_and_then_a_person_is_called(crm):
    crm.model.return_value = dm_manager.FALLBACK_REPLY
    message("Logo qancha?", ago=60)
    message("Bormisiz?", uid="m1b", ago=40)
    assert await crm_reply.run_once(crm) == 0 and state() == [] and crm.runs == []
    message("Alo", uid="m2", ago=30, chat="chat-2")
    message("Logo", uid="m0", ago=2000, chat="chat-3")
    await crm_reply.run_once(crm)
    assert crm.model.await_count == 3  # har suhbat bir martadan soʻraladi, keyin 10 daqiqa kutadi
    assert crm.team.call_count == 1 and "javob yoza olmadi" in crm.team.call_args[0][0]


@pytest.mark.asyncio
async def test_voice_without_text_is_asked_to_be_written(crm):
    message("", message_type="voice")
    assert await crm_reply.run_once(crm) == 1
    crm.model.assert_not_awaited()
    assert crm.runs == [crm_reply.ONLY_TEXT]


@pytest.mark.asyncio
async def test_model_is_not_paid_before_the_field_and_bot_exist(crm):
    crm.names["items"] = "Boshqa nom"
    message("Logo qancha?")
    assert await crm_reply.run_once(crm) == 0
    crm.model.assert_not_awaited()


@pytest.mark.asyncio
async def test_lead_is_found_by_contact_when_the_event_has_no_lead(crm):
    message("Logo qancha?", entity_type="", entity_id="")
    assert await crm_reply.run_once(crm) == 1


@pytest.mark.asyncio
async def test_webhook_form_is_read_only_when_the_route_is_on(crm, monkeypatch):
    from src.api.routes import amocrm_receipt
    from src.services.core.crm.parallel import runtime

    monkeypatch.setattr(runtime, "nudge", MagicMock())
    row = {"id": "f1", "chat_id": "c9", "contact_id": "41", "origin": "instagram_business", "text": "Salom",
           "created_at": str(int(time.time()) - 30), "author][type": "external", "author][name": "Ali"}
    form = {f"message[add][0][{key}]": value for key, value in row.items()}
    stored = []
    for value in ("0", "1"):
        monkeypatch.setenv("INSTAGRAM_CRM_REPLY", value)
        await amocrm_receipt.record_delivery(form, True)
        with crm_inbox._db() as db:
            stored.append([(r["side"], r["text"], r["name"]) for r in db.execute("SELECT * FROM ig_crm_messages")])
    assert stored == [[], [("mijoz", "Salom", "Ali")]]
    assert list(direct_events._messages({"outgoing_message[add][0][text]": "Ha"})) == []


@pytest.mark.asyncio
async def test_talk_that_starts_from_our_private_reply_is_continued_at_once(crm, monkeypatch):
    """Izohga yozgan shaxsiy javobimiz amoCRMʼdan «jamoa yozdi» boʻlib qaytadi: Oisha oʻz gapini taniydi."""
    monkeypatch.setattr(api_helpers.requests, "post", MagicMock(return_value=MagicMock(status_code=200)))
    question = "Assalomu alaykum! Logo qaysi biznes uchun kerak?"
    assert instagram_agent.send_ig_private_reply("izoh-1", question, "t")
    message(question, uid="out-1", ago=60, side="outgoing_message")
    message("kafe", uid="m2", ago=25)
    assert await crm_reply.run_once(crm) == 1  # 15 daqiqa kutilmaydi
    assert crm.model.await_args[0][1] == [{"role": "assistant", "content": question}]


@pytest.mark.asyncio
async def test_team_is_not_called_for_every_line_of_one_complaint(crm):
    crm.model.return_value = 'Uzr. [LEAD_DATA: {"service_request": false, "serious": true, "odam": "shikoyat"}]'
    for number, text in enumerate(("Logoyim qani?", "Javob bering", "Nega jimsizlar")):
        message(text, uid=f"m{number}", ago=40 - number)
        await crm_reply.run_once(crm)
    assert crm.model.await_count == 3 and crm.team.call_count == 1 and crm.runs == []


@pytest.mark.asyncio
async def test_replaced_bot_is_found_again_after_an_error(crm):
    message("Logo qancha?")
    crm.fail_write = True
    await crm_reply.run_once(crm)
    assert crm_deal._ids == {}


@pytest.mark.asyncio
async def test_comments_rely_on_this_route_only_when_it_is_fully_on(monkeypatch):
    """Oisha Directni oʻqisa, izohda raqam soʻralmaydi va Meta orqali ikkinchi suhbat yuritilmaydi."""
    monkeypatch.setenv("INSTAGRAM_LEAD_DIALOG_ENABLED", "1")
    monkeypatch.setattr(lead_dialog, "_readable", True)
    db = MagicMock(get_state=AsyncMock(return_value={"u1": {}}))
    seen = []
    for value in ("0", "test", "1"):
        monkeypatch.setenv("INSTAGRAM_CRM_REPLY", value)
        seen.append((lead_dialog.lead_dialog_enabled(), lead_dialog.dialog_works(), await lead_dialog.has_dialog(db, "u1")))
    assert seen == [(True, True, True), (True, True, True), (False, True, False)]
    monkeypatch.setattr(lead_dialog, "_readable", False)
    assert lead_dialog.ask_phone_in_comment("Rahmat!") == "Rahmat!"


def test_own_messages_are_not_stored_while_the_route_is_off(crm, monkeypatch):
    monkeypatch.setenv("INSTAGRAM_CRM_REPLY", "0")
    api_helpers.mark_own("Salom")
    with crm_inbox._db() as db:
        assert db.execute("SELECT COUNT(*) FROM ig_crm_own").fetchone()[0] == 0


def test_only_the_trial_is_on_by_default_and_the_full_route_silences_meta(monkeypatch):
    monkeypatch.delenv("INSTAGRAM_CRM_REPLY", raising=False)
    monkeypatch.setenv("INSTAGRAM_DM_AUTOREPLY", "1")
    assert crm_reply.mode() == "test" and dm_manager.autoreply_enabled()
    monkeypatch.setenv("INSTAGRAM_CRM_REPLY", "0")
    assert crm_reply.mode() == ""
    monkeypatch.setenv("INSTAGRAM_CRM_REPLY", "1")
    assert not dm_manager.autoreply_enabled()
