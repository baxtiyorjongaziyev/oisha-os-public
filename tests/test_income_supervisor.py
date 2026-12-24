import asyncio
from unittest.mock import MagicMock

import pytest

from src.services.core.finance import income_supervisor as sup

REAL_LOAD_TEAM = sup.team_directory.load_team


@pytest.fixture(autouse=True)
def _isolate_state(tmp_path, monkeypatch):
    monkeypatch.setattr(sup, "_ALERTED_STATE_PATH", tmp_path / "alerted.json")
    monkeypatch.setattr(sup, "_ALERTED_RECORD_IDS", set())
    monkeypatch.setattr(sup, "_ALERTED_LOADED", False)
    monkeypatch.setattr(sup, "_ASKS_STATE_PATH", tmp_path / "asks.json")
    monkeypatch.setattr(sup, "_ASKS", {})
    monkeypatch.setattr(sup, "_ASKS_LOADED", False)
    sent = []
    monkeypatch.setattr(sup, "_dispatch_supervisor_alert", lambda text: sent.append(text) or True)

    def fake_ask(text, reply_to=None):
        sent.append(text)
        return 1000 + len(sent)

    monkeypatch.setattr(sup, "_dispatch_ask", fake_ask)
    monkeypatch.setattr(sup, "_TEAM_ALERTED", False)

    async def fake_team(force=False):
        return TEAM

    monkeypatch.setattr(sup.team_directory, "load_team", fake_team)
    return sent


# Sintetik Jamoa jadvali (Airtable "Jamoa" koʻrinishida)
TEAM = sup.team_directory.parse_team([
    {"id": "rec8fmSHRpZi5Rx9N", "fields": {"fldpFHnQG26nrlCBu": "Tetamura Tetaborova",
                                           "fldRnEcOqUedLT1X6": "@teta_yordamchi",
                                           "fld0MRh74WPPH1pNV": {"name": "Business Assistent"}}},
    {"id": "recndwD6R8Wk3CNtY", "fields": {"fldpFHnQG26nrlCBu": "Omeganzerin Omegayodova",
                                           "fldRnEcOqUedLT1X6": "@OmeganzerinJonbranding",
                                           "fld0MRh74WPPH1pNV": {"name": "Sales"}}},
    {"id": "recDbMupPcviBctAd", "fields": {"fldpFHnQG26nrlCBu": "Sigmon Sigmayeva",
                                           "fldRnEcOqUedLT1X6": "@SigmonJonbranding",
                                           "fld0MRh74WPPH1pNV": {"name": "Sales"}}},
    {"id": "recUztelecom00001", "fields": {"fldpFHnQG26nrlCBu": "Uztelecom", "fld0MRh74WPPH1pNV": {"name": "Sales"}}},
])


def _at(records, update_ok=True):
    at = MagicMock()
    at.get_transactions.return_value = records
    at.update_project_fields.return_value = update_ok
    return at


def _crm(leads):
    crm = MagicMock()

    async def search_leads(term, limit=3):
        return leads

    crm.search_leads = search_leads
    return crm


REC = {"id": "recX", "fields": {"Turi": "Kirim", "Sana": "2026-09-20", "Tranzaksiya": "Kirim - Asl kids",
                                "Summa UZS": 8_000_000, "Izoh": "#kirim"}}


def test_unresolved_alert_survives_restart(_isolate_state):
    sent = _isolate_state
    asyncio.run(sup.supervise_recent_incomes(_at([REC]), _crm([])))
    assert len(sent) == 1
    # Simulate process restart: memory wiped, file stays.
    sup._ALERTED_RECORD_IDS.clear()
    sup._ALERTED_LOADED = False
    asyncio.run(sup.supervise_recent_incomes(_at([REC]), _crm([])))
    assert len(sent) == 1


def test_no_resolved_alert_when_airtable_update_fails(_isolate_state):
    sent = _isolate_state
    lead = {"id": 1, "name": "x", "responsible_user_id": 13000001,
            "_embedded": {"tags": [{"name": "menejer:Tetamura"}]}}
    stats = asyncio.run(sup.supervise_recent_incomes(_at([REC], update_ok=False), _crm([lead])))
    assert sent == []
    assert stats["resolved"] == 0


def test_resolved_alert_when_update_ok(_isolate_state):
    sent = _isolate_state
    lead = {"id": 1, "name": "x", "responsible_user_id": 13000001,
            "_embedded": {"tags": [{"name": "menejer:Tetamura"}]}}
    stats = asyncio.run(sup.supervise_recent_incomes(_at([REC]), _crm([lead])))
    assert stats["resolved"] == 1 and len(sent) == 1 and "Tetamura" in sent[0]


def test_cancelled_income_is_skipped(_isolate_state):
    rec = {"id": "recC", "fields": dict(REC["fields"], Holat={"name": "Bekor qilingan"})}
    stats = asyncio.run(sup.supervise_recent_incomes(_at([rec]), _crm([])))
    assert stats["checked"] == 0 and _isolate_state == []


def test_failed_telegram_delivery_retries_next_cycle(_isolate_state, monkeypatch):
    calls = []
    monkeypatch.setattr(sup, "_dispatch_ask", lambda text, reply_to=None: calls.append(text) and None)
    asyncio.run(sup.supervise_recent_incomes(_at([REC]), _crm([])))
    asyncio.run(sup.supervise_recent_incomes(_at([REC]), _crm([])))
    assert len(calls) == 2 and "recX" not in sup._ALERTED_RECORD_IDS


def test_linked_project_seller_is_used(_isolate_state, monkeypatch):
    monkeypatch.setattr(sup, "_fetch_project_record", lambda rid: {"fields": {"Sotuvchi": ["recfj3ExodGmnN2VW"]}})
    rec = {"id": "recL", "fields": dict(REC["fields"], Loyiha=["recProj"])}
    res = asyncio.run(sup.resolve_seller_for_income(rec, airtable_sync=MagicMock(), amocrm_sync=None))
    assert res["seller_id"] == "recfj3ExodGmnN2VW" and res["source"] == "Loyiha kartasi"


def test_seller_name_comes_from_jamoa_table(_isolate_state):
    """Yozuv Airtable da qayta nomlangan boʻlsa (Gammagul -> Omeganzerin), xabar yangi ismni koʻrsatadi."""
    msg = sup._resolved_message(REC["fields"], {"seller_id": "recndwD6R8Wk3CNtY", "source": "Loyiha kartasi"}, TEAM)
    assert "Omeganzerin Omegayodova @OmeganzerinJonbranding" in msg and "Gammagul" not in msg
    assert "topilmadi" in sup._resolved_message(REC["fields"], {"seller_id": "recNone", "source": "x"}, TEAM)


def test_lead_tag_beats_shared_account(_isolate_state):
    lead = {"id": 1, "name": "x", "responsible_user_id": 13000001,
            "_embedded": {"tags": [{"name": "menejer:Sigmona"}]}}
    stats = asyncio.run(sup.supervise_recent_incomes(_at([REC]), _crm([lead])))
    sent = _isolate_state
    assert stats["resolved"] == 1 and "Sigmon Sigmayeva" in sent[0] and "AmoCRM teg" in sent[0]


def test_izoh_name_from_jamoa_and_no_false_matches():
    rec = {"id": "recN", "fields": dict(REC["fields"], Izoh="Omeganzerin sotdi")}
    res = asyncio.run(sup.resolve_seller_for_income(rec, team=TEAM))
    assert res["seller_id"] == "recndwD6R8Wk3CNtY"
    rec2 = {"id": "recU", "fields": dict(REC["fields"], Izoh="Uztelecom uchun logo")}
    assert asyncio.run(sup.resolve_seller_for_income(rec2, team=TEAM)) is None  # Telegrami yoʻq yozuv
    assert sup.team_directory.find_seller(TEAM, "Sigmona") == "recDbMupPcviBctAd"
    assert sup.team_directory.find_seller(TEAM, "Gammagul") is None


def test_team_table_failure_alerts_once(_isolate_state, monkeypatch):
    async def broken(force=False):
        raise sup.team_directory.TeamDirectoryError("404")

    monkeypatch.setattr(sup.team_directory, "load_team", broken)
    lead = {"id": 1, "name": "x", "responsible_user_id": 13000001}
    asyncio.run(sup.supervise_recent_incomes(_at([REC], update_ok=False), _crm([lead])))
    asyncio.run(sup.supervise_recent_incomes(_at([REC], update_ok=False), _crm([lead])))
    sent = _isolate_state
    assert sum("Jamoa jadvalini" in t for t in sent) == 1


def test_tags_without_single_seller_do_not_fall_back():
    """Teg bor, lekin aniq bitta sotuvchiga olib bormasa — umumiy akkaunt egasiga yozilmaydi."""
    two = {"id": 1, "responsible_user_id": 13000001,
           "_embedded": {"tags": [{"name": "menejer:Sigmona"}, {"name": "menejer:Tetamura"}]}}
    assert sup._lead_resolution(two, TEAM, "x") is None
    # "Sotuv boʻlimi" umumiy akkaunti bitta odam emas: tegsiz lid Tetamuraga yozilmaydi.
    plain = {"id": 2, "responsible_user_id": 13000001, "_embedded": {"tags": []}}
    assert sup._lead_resolution(plain, TEAM, "x") is None


def test_duplicate_first_names_are_ambiguous_and_label_escaped():
    team = dict(TEAM)
    team["recDup00000000001"] = {"name": "Sigmon <b>Boshqa", "handle": "@x", "role": "Sales"}
    assert "sigmon" not in sup.team_directory.name_index(team)
    assert sup.team_directory.find_seller(team, "Sigmona") is None
    assert "&lt;b&gt;" in sup.team_directory.seller_label(team, "recDup00000000001")


def test_load_team_reads_airtable(monkeypatch):
    from src.services.core.crm import airtable_payment_sync as aps

    asked = {}

    async def fake_list(table, params, max_pages=50):
        asked["table"] = table
        return [{"id": "recDbMupPcviBctAd", "fields": {"fldpFHnQG26nrlCBu": "Sigmon Sigmayeva",
                                                       "fldRnEcOqUedLT1X6": "SigmonJonbranding",
                                                       "fld0MRh74WPPH1pNV": {"name": "Sales"}}}]

    monkeypatch.setattr(aps, "_airtable_list", fake_list)
    monkeypatch.setattr(sup.team_directory, "_cache", {"at": 0.0, "team": None})
    team = asyncio.run(REAL_LOAD_TEAM(force=True))
    assert asked["table"] == sup.team_directory.JAMOA_TABLE
    assert sup.team_directory.seller_label(team, "recDbMupPcviBctAd") == "Sigmon Sigmayeva @SigmonJonbranding"


# --- Menejerlarning oʻzidan soʻrash ---

def test_unresolved_asks_managers_not_owner(_isolate_state):
    sent = _isolate_state
    asyncio.run(sup.supervise_recent_incomes(_at([REC]), _crm([])))
    assert len(sent) == 1
    msg = sent[0]
    for handle in ("@teta_yordamchi", "@OmeganzerinJonbranding", "@SigmonJonbranding"):
        assert handle in msg
    assert "kim yopgan" in msg and "Uztelecom" not in msg
    assert sup.pending_record_for(-1009000001001, 1001) == "recX"


def test_owner_is_not_tagged():
    team = dict(TEAM)
    team["reccXjZIGIcRezKgB"] = {"name": "Baxtiyorjon Gaziyev", "handle": "@baxtiyorjongaziyev", "role": "Ceo"}
    assert "@baxtiyorjongaziyev" not in sup.ask_targets(team)


def test_one_reminder_after_a_day_in_work_hours(_isolate_state):
    from datetime import datetime

    sent = _isolate_state
    asyncio.run(sup.supervise_recent_incomes(_at([REC]), _crm([])))
    ask = sup._ASKS["recX"]
    day_later = ask["at"] + sup.REMIND_AFTER_SECONDS + 1
    assert not sup._remind_once(REC, True, TEAM, now_ts=ask["at"] + 60, now=datetime(2026, 12, 11, 11, 0))
    assert not sup._remind_once(REC, True, TEAM, now_ts=day_later, now=datetime(2026, 12, 11, 22, 0))
    assert sup._remind_once(REC, True, TEAM, now_ts=day_later, now=datetime(2026, 12, 11, 11, 0))
    assert "Eslatma" in sent[-1] and len(ask["msgs"]) == 2
    assert not sup._remind_once(REC, True, TEAM, now_ts=day_later * 2, now=datetime(2026, 12, 12, 11, 0))
    assert sup.pending_record_for(-1009000001001, ask["msgs"][1]) == "recX"


def test_settled_records_close_the_question(_isolate_state):
    asyncio.run(sup.supervise_recent_incomes(_at([REC]), _crm([])))
    assert "recX" in sup._ASKS
    asyncio.run(sup.supervise_recent_incomes(_at([]), _crm([])))  # Airtableʼda sotuvchi qoʻyildi
    assert "recX" not in sup._ASKS


def test_record_seller_answer_writes_airtable(_isolate_state):
    asyncio.run(sup.supervise_recent_incomes(_at([REC]), _crm([])))
    at = _at([])
    assert asyncio.run(sup.record_seller_answer("recX", "recDbMupPcviBctAd", at))
    at.update_project_fields.assert_called_once_with("recX", {"Sotuvchi": ["recDbMupPcviBctAd"]})
    assert "recX" not in sup._ASKS
