"""Egasining shaxsiy suhbati guruhga ham, kartaga ham yozilmaydi; mijoz suhbati esa yoʻqolmaydi."""
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.schedulers import speed_to_lead_touch
from src.services.call_analytics.contact_routing import ROUTING_KEY
from src.services.call_analytics import private_calls
from src.services.call_analytics.private_calls import is_client_lead, is_team_card, is_team_phone, sounds_private
from src.services.call_analytics.sales_control import PIPELINE_ID, SELLER_FIELD_ID
from src.services.core.call_analyzer import CallAnalyzer
from src.services.core.crm.amocrm_pipeline_config import HR_PIPELINE_ID

LEAD, CONTACT = 10, 900
PIPELINE, STATUS = 11695122, 91454058
TELEGRAM, TASK, LOG, C360 = (
    "_notify_telegram_call_analysis", "_create_follow_up_task", "_log_call_analysis", "_sync_call_to_customer_360",
)
SELLER_ONLY = [{"field_id": SELLER_FIELD_ID, "values": [{"value": "Egasi"}]}]
# Moizvonki qoʻngʻiroqdan ochgan karta: AI qoʻygan teglar va "Sotuvchi" mijozlik izi emas.
EMPTY_CARD = {
    "id": LEAD, "name": "Call to +998000000000 (Answered)", "price": 0, "status_id": 1, "pipeline_id": PIPELINE_ID,
    "custom_fields_values": SELLER_ONLY,
    "_embedded": {"tags": [{"name": "Mijoz"}, {"name": "Iliq"}, {"name": "Telegram matched"}, {"name": "Outgoing"}]},
}
SERVICE = [*SELLER_ONLY, {"field_id": 5, "values": [{"value": "Patentlash"}]}]
CLIENTS = {
    "price": {**EMPTY_CARD, "price": 9_000_000},
    "sale": {**EMPTY_CARD, "status_id": 142},
    "field": {**EMPTY_CARD, "custom_fields_values": SERVICE},
    "ad": {**EMPTY_CARD, "_embedded": {"tags": [{"name": "Facebook Lead Ads"}]}},
}


def _note(**extra) -> dict:
    return {
        "id": 70, "entity_id": CONTACT, "note_type": "call_out", "created_at": 1_700_000_000,
        "params": {"source": "moizvonkiru", "uniq": "555", "duration": 94, "link": "https://cdn.example.com/a.mp3"},
        **extra,
    }


class FakeDb:
    def __init__(self):
        self.con = sqlite3.connect(":memory:")
        self.con.row_factory = sqlite3.Row

    async def execute(self, sql, params=()):
        return [dict(row) for row in self.con.execute(sql, params).fetchall()]


@pytest.fixture
def run(monkeypatch):
    """Bitta suhbatni haqiqiy oqimdan oʻtkazadi; faqat tarmoq va AI oʻrniga soxtasi."""

    async def _run(
        category, fit="Mos emas", leads=(EMPTY_CARD,), phone_owner=None, note=None, approval=False, **analysis,
    ):
        by_id = {lead["id"]: lead for lead in leads if lead}
        ids = [lead["id"] if lead else 404 for lead in leads]
        amocrm = MagicMock()
        amocrm.get_contact_linked_leads = AsyncMock(return_value=[{"id": item} for item in ids])
        amocrm.get_lead = AsyncMock(side_effect=lambda lead_id: by_id.get(lead_id))
        amocrm.add_lead_tag = AsyncMock()
        amocrm.update_lead_status = AsyncMock(return_value=True)
        del amocrm._authed_request  # karta kontaktlari ham get_lead orqali olinadi
        monkeypatch.setattr(private_calls, "RETRY_SECONDS", 0)
        analyzer = CallAnalyzer(amocrm=amocrm, db=FakeDb())
        analyzer.approval_service = SimpleNamespace(send_for_approval=AsyncMock()) if approval else None
        analyzer._fetch_audio_bytes = AsyncMock(return_value=(b"audio", "audio/mpeg"))
        analyzer._transcribe_inline = AsyncMock(return_value="[00:01] Mijoz: maxfiy gap\n[00:05] Menejer: xoʻp")
        analyzer.analyze_transcript = AsyncMock(return_value={
            "category": category, "biznes_mosligi": fit, "summary": "maxfiy gap", "client_mood": "Neytral",
            "next_steps": "maxfiy qadam", **analysis,
        })
        analyzer._queue_salescoach_voice = MagicMock()
        for name in (TELEGRAM, TASK, LOG, C360):
            setattr(analyzer, name, AsyncMock(return_value=""))
        staff = SimpleNamespace(role=phone_owner) if phone_owner else None
        monkeypatch.setattr(speed_to_lead_touch, "call_staff", lambda _note: staff)
        monkeypatch.setattr("src.services.call_analytics.runner.route_call_crm", AsyncMock())
        analyzer.done = await analyzer._process_single_call_note(
            note or _note(), LEAD, [], "", "", None, True, True, 10, None,
        )
        analyzer.closed = await analyzer._is_call_processed("555")
        return analyzer

    return _run


def _nothing_leaked(analyzer) -> bool:
    analyzer.amocrm.add_lead_note.assert_not_called()
    analyzer._queue_salescoach_voice.assert_not_called()
    for name in (TELEGRAM, TASK, C360, LOG):
        getattr(analyzer, name).assert_not_awaited()
    return True


def _only_on_the_card(analyzer) -> bool:
    analyzer._queue_salescoach_voice.assert_not_called()
    for name in (TELEGRAM, TASK, C360, LOG):
        getattr(analyzer, name).assert_not_awaited()
    return analyzer.done and analyzer.closed and analyzer.amocrm.add_lead_note.call_count == 2


def _written_as_usual(analyzer) -> bool:
    return analyzer.done and analyzer.amocrm.add_lead_note.call_count == 2 and (
        getattr(analyzer, TELEGRAM).await_count == 1) and analyzer._queue_salescoach_voice.call_count == 1


@pytest.mark.parametrize("category, fit", [
    ("Shaxsiy", "Noaniq"), ("Oila", "Mos emas"), ("Boshqa", "Mos emas"),
])
@pytest.mark.parametrize("phone_owner", [None, "admin"])
@pytest.mark.parametrize("approval", [False, True])
async def test_owner_private_call_leaves_only_a_tag(run, category, fit, phone_owner, approval):
    analyzer = await run(category, fit, phone_owner=phone_owner, approval=approval)

    assert not analyzer.done and _nothing_leaked(analyzer)
    analyzer.amocrm.add_lead_tag.assert_awaited_once_with(LEAD, "Shaxsiy")
    assert analyzer.closed  # keyingi skanda qayta tahlil qilinmaydi


async def test_owner_private_card_leaves_the_sales_pipeline(run):
    analyzer = await run("Shaxsiy", phone_owner="admin")
    analyzer.amocrm.update_lead_status.assert_awaited_once_with(LEAD, STATUS, pipeline_id=PIPELINE)


async def test_failed_move_is_repeated(run, monkeypatch):
    answers = iter([False, RuntimeError("timeout"), True])

    async def update(*_args, **_kwargs):
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        return answer

    lead = {"id": LEAD, "pipeline_id": PIPELINE_ID}
    monkeypatch.setattr(private_calls, "RETRY_SECONDS", 0)
    await private_calls._move_out_of_sales(SimpleNamespace(update_lead_status=update), lead)
    assert next(answers, None) is None


@pytest.mark.parametrize("category, card, phone_owner", [
    ("Shaxsiy", EMPTY_CARD, None),  # telefon egasi aniq emas
    ("Shaxsiy", EMPTY_CARD, "seller"),
    ("Shaxsiy", {**EMPTY_CARD, "pipeline_id": 1}, "admin"),  # allaqachon boshqa voronkada
    ("Shaxsiy", CLIENTS["price"], "admin"),
    ("Mijoz", EMPTY_CARD, "admin"),
])
async def test_other_cards_stay_where_they_are(run, category, card, phone_owner):
    analyzer = await run(category, leads=(card,), phone_owner=phone_owner)
    analyzer.amocrm.update_lead_status.assert_not_awaited()


@pytest.mark.parametrize("category, fit", [
    ("Mijoz", "Biznesga mos"), ("Mijoz", "Mos emas"),
    ("Boshqa", "Qisman mos"), ("Boshqa", "Noaniq"),
])
async def test_new_client_who_calls_the_owner_is_still_written(run, category, fit):
    assert _written_as_usual(await run(category, fit, phone_owner="admin"))


@pytest.mark.parametrize("card", CLIENTS.values(), ids=CLIENTS)
async def test_known_client_stays_on_the_card_but_not_in_the_group(run, card):
    assert _only_on_the_card(await run("Shaxsiy", leads=(card,), phone_owner="admin", approval=True))


async def test_known_client_with_unclear_topic_is_written_as_usual(run):
    assert _written_as_usual(await run("Boshqa", leads=(CLIENTS["ad"],)))


async def test_client_history_on_another_card_of_the_contact_counts(run):
    """30-dekabrdagi tuzatish: bir nechta bitimi bor mijoz suhbati yoʻqolmasin."""
    sold = {**CLIENTS["price"], "id": 11}
    note = _note(**{ROUTING_KEY: {"several_open": False}})
    analyzer = await run("Boshqa", leads=(EMPTY_CARD, sold), note=note)
    assert _written_as_usual(analyzer)


async def test_webhook_note_points_to_the_contact_by_element_id(run):
    sold = {**CLIENTS["price"], "id": 11}
    note = _note(entity_id=None, element_type="1", element_id=str(CONTACT))
    assert _written_as_usual(await run("Boshqa", leads=(EMPTY_CARD, sold), note=note))


async def test_note_on_the_lead_itself_still_finds_the_other_cards(run):
    card = {**EMPTY_CARD, "_embedded": {**EMPTY_CARD["_embedded"], "contacts": [{"id": CONTACT}]}}
    sold = {**CLIENTS["price"], "id": 11}
    assert _only_on_the_card(await run("Shaxsiy", leads=(card, sold), phone_owner="admin", note=_note(entity_id=LEAD)))


async def test_webhook_note_without_the_phone_account_waits_for_the_scan(run):
    note = {"element_type": "1", "element_id": str(CONTACT), "note_type": "10", "uniq": "555", "duration": "94",
            "link": "https://cdn.example.com/a.mp3"}
    analyzer = await run("Shaxsiy", note=note)
    assert not analyzer.done and not analyzer.closed and _nothing_leaked(analyzer)
    analyzer.amocrm.add_lead_tag.assert_not_awaited()


async def test_employee_call_is_not_touched(run):
    assert _written_as_usual(await run("Shaxsiy", phone_owner="seller"))


async def test_unreadable_card_leaves_the_call_for_the_next_scan(run):
    for leads, category in (((EMPTY_CARD, None), "Shaxsiy"), ((None,), "Mijoz")):
        analyzer = await run(category, leads=leads)
        assert not analyzer.done and not analyzer.closed and _nothing_leaked(analyzer)
        analyzer.amocrm.add_lead_tag.assert_not_awaited()


async def test_phone_lookup_failure_keeps_the_call_private(run, monkeypatch):
    note = _note()
    note["params"] = {**note["params"], "uniq": ""}
    analyzer = await run("Oila", note=note)
    assert _nothing_leaked(analyzer)


def _tagged(*names, **extra) -> dict:
    return {**EMPTY_CARD, "_embedded": {"tags": [{"name": name} for name in names]}, **extra}


TEAM_CARD = _tagged("Mijoz", "Jamoa", "Hamkor/Jamoa")


@pytest.mark.parametrize("phone_owner", [None, "admin", "seller"])
@pytest.mark.parametrize("approval", [False, True])
async def test_call_with_a_team_member_is_written_nowhere(run, phone_owner, approval):
    """1-yanvar: egasi va moliyachi suhbati sotuv guruhiga "eʼtiroz" boʻlib chiqqan edi."""
    analyzer = await run("Mijoz", "Biznesga mos", leads=(TEAM_CARD,), phone_owner=phone_owner, approval=approval)
    assert not analyzer.done and analyzer.closed and _nothing_leaked(analyzer)
    analyzer._transcribe_inline.assert_not_awaited()


@pytest.mark.parametrize("approval", [False, True])
async def test_owner_team_talk_without_tags_stays_on_the_card_only(run, approval):
    assert _only_on_the_card(await run("Jamoa", "Biznesga mos", phone_owner="admin", approval=approval))


async def test_job_candidate_and_seller_team_talk_are_written_as_usual(run):
    hr_card = {**TEAM_CARD, "pipeline_id": HR_PIPELINE_ID}
    assert _written_as_usual(await run("Jamoa", leads=(hr_card,), phone_owner="admin", hr_nomzod=True))
    assert _written_as_usual(await run("Jamoa", phone_owner="admin", hr_nomzod=True))
    assert _written_as_usual(await run("Jamoa", phone_owner="seller"))


async def test_team_member_number_is_not_analysed(run, monkeypatch):
    from src.services.core.crm import team_roster

    monkeypatch.setattr(team_roster, "find_staff", lambda digits: object() if digits == "000000001" else None)
    assert is_team_phone("+998 00 000-00-01") and not is_team_phone("+998000000002") and not is_team_phone("")
    note = _note()
    note["params"] = {**note["params"], "phone": "+998000000001"}
    analyzer = await run("Mijoz", note=note)
    assert not analyzer.done and _nothing_leaked(analyzer)
    analyzer._transcribe_inline.assert_not_awaited()


def test_one_team_tag_or_client_history_is_not_a_team_card():
    assert is_team_card(TEAM_CARD)
    assert not is_team_card(_tagged("Jamoa")) and not is_team_card(_tagged("Hamkor/Jamoa"))
    assert not is_team_card(_tagged("Jamoa", "Hamkor/Jamoa", price=5))


def test_signals():
    assert not is_client_lead(EMPTY_CARD)
    assert all(map(is_client_lead, CLIENTS.values()))
    phone = [{"field_id": 7, "field_code": "PHONE", "values": [{"value": "+998000000000"}]}]
    assert not is_client_lead({**EMPTY_CARD, "custom_fields_values": phone})
    assert not is_client_lead({**EMPTY_CARD, "status_id": 142, "pipeline_id": 1})  # boshqa voronka sotuv emas
    assert sounds_private("Boshqa", {"biznes_mosligi": " mos EMAS "})
    assert not sounds_private("Boshqa", {})
