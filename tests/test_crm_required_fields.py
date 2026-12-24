"""Suhbatdan majburiy maydonlarni toʻldirish va bosqich oʻtkazish."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from src.services.call_analytics import crm_automation_config as cfg
from src.services.call_analytics import crm_automation_hook as hook
from src.services.call_analytics import crm_required_fields as rf
from src.services.call_analytics.crm_actions import CrmActionPlanner, EnumFillAction, FieldFillAction, StageAction
from tests.test_crm_automation_store import FakeDb
from tests.test_crm_executor import FakeAmo

SOHA, FORMAT, SERVICE = 1034673, 1427499, 1552241
ALL = [cfg.STATUS_KVALIFIKATSIYA, cfg.STATUS_UCHRASHUV]


def _raw(field_id, name, kind, statuses, enums=()):
    return {
        "id": field_id, "name": name, "type": kind,
        "required_statuses": [{"pipeline_id": cfg.SALES_PIPELINE_ID, "status_id": s} for s in statuses],
        "enums": [{"id": i, "value": v} for i, v in enums] or None,
    }


RAW = [
    _raw(cfg.FIELD_LEAD_SOURCE, "Lead manbasi", "select", ALL, [(965711, "Target"), (965713, "Tavsiya orqali")]),
    _raw(SOHA, "Faoliyat sohasi", "select", ALL, [(965751, "Ta’lim"), (965757, "Savdo")]),
    _raw(SERVICE, "Xizmat", "multiselect", ALL, [(1377811, "Logo"), (1377819, "Patentlash")]),
    _raw(FORMAT, "Uchrashuv formati", "select", [cfg.STATUS_UCHRASHUV], [(1269419, "Online")]),
    _raw(cfg.FIELD_SELLER, "Sotuvchi", "select", ALL, [(1390509, "Tetamura")]),
    _raw(cfg.FIELD_BRAND_NAME, "Brend / Biznes nomi", "text", [cfg.STATUS_KELISHUV_YOPISH]),
    {"id": 1, "name": "Ixtiyoriy", "type": "text", "required_statuses": []},
]
TRANSCRIPT = (
    "Sotuvchi: Assalomu alaykum. Mijoz: Menga logo va patentlash kerak edi. "
    "Mijoz: O'quv markazimiz bor, nomi Bilim Plus. Sotuvchi: Ertaga onlayn uchrashamizmi? Mijoz: Ha, onlayn bo'lsin."
)


def _item(value, quote, confidence=0.95):
    return {"qiymat": value, "dalil": quote, "ishonch": confidence}


GOOD = {
    "maydonlar": {
        str(SERVICE): _item(["Logo", "Patentlash"], "menga logo va patentlash kerak"),
        str(SOHA): _item(["Ta'lim"], "oʻquv markazimiz bor"),
        str(FORMAT): _item("Online", "ha, onlayn bo'lsin"),
        str(cfg.FIELD_BRAND_NAME): _item(["Bilim Plus"], "nomi Bilim Plus"),
    },
    "ehtiyoj": {"dalil": "menga logo va patentlash kerak", "ishonch": 0.95},
    "uchrashuv_otdi": {"dalil": None, "ishonch": 0.0},
}


class Router:
    def __init__(self, data):
        self.data = data
        self.prompts = []

    async def generate_text(self, prompt, **_):
        self.prompts.append(prompt)
        if isinstance(self.data, Exception):
            raise self.data
        return SimpleNamespace(text=json.dumps(self.data))


class Amo(FakeAmo):
    base_url = "https://example.test"

    def __init__(self, status=cfg.STATUS_YANGI, fields=None, tags=("Tetamura", "Target"), later=None):
        super().__init__()
        self.lead = {
            "id": 5, "status_id": status,
            "custom_fields_values": [
                {"field_id": k, "values": [{"value": v}]} for k, v in (fields or {}).items()
            ],
            "_embedded": {"tags": [{"name": t} for t in tags]},
        }
        self.later = later
        self.reads = 0

    async def get_lead(self, lead_id):
        self.reads += 1
        return {**self.lead, **self.later} if self.later and self.reads > 1 else self.lead

    async def _request_with_auth(self, fn, url, **kwargs):
        return SimpleNamespace(status_code=200, json=lambda: {"_embedded": {"custom_fields": RAW}})

    async def patch_lead(self, lead_id, payload):
        field = payload["custom_fields_values"][0]
        self.calls.append(("enum", field["field_id"], [v["enum_id"] for v in field["values"]]))
        return True


@pytest.fixture(autouse=True)
def _fresh_cache(monkeypatch):
    monkeypatch.setattr(rf, "_cache", {"at": 0.0, "fields": []})


def _run(monkeypatch, amo, data=GOOD, transcript=TRANSCRIPT, state=None, **analysis):
    router = Router(data)
    monkeypatch.setattr("src.services.utils.free_ai_router.get_free_ai_router", lambda: router)
    base = {"natija": "uchrashuv_kelishildi", "natija_ishonch": 0.95, "rubrik_amal_qiladi": True}
    result = asyncio.run(
        hook.run_crm_automation(FakeDb(state or {}), amo, 5, {**base, **analysis}, transcript=transcript)
    )
    return result, router


def _parse(data):
    return rf.parse_extraction(data, rf.parse_required_fields(RAW), TRANSCRIPT)


def test_fills_required_fields_and_moves_stage(monkeypatch):
    amo = Amo()
    _run(monkeypatch, amo)
    assert ("enum", SERVICE, [1377811, 1377819]) in amo.calls
    assert ("enum", SOHA, [965751]) in amo.calls
    assert ("enum", FORMAT, [1269419]) in amo.calls
    assert ("enum", cfg.FIELD_LEAD_SOURCE, [965711]) in amo.calls
    assert ("enum", cfg.FIELD_SELLER, [1390509]) in amo.calls
    assert ("fields", 5, {cfg.FIELD_BRAND_NAME: "Bilim Plus"}) in amo.calls
    assert amo.calls[-1] == ("status", 5, cfg.STATUS_UCHRASHUV)  # bosqich maydonlardan keyin, vazifa yoʻq


def test_unsaid_required_field_becomes_task_not_guess(monkeypatch):
    amo = Amo(tags=())
    _run(monkeypatch, amo, data={"maydonlar": {}})
    assert not [c for c in amo.calls if c[0] in ("enum", "fields")]
    assert ("status", 5, cfg.STATUS_UCHRASHUV) in amo.calls
    task = next(c[2] for c in amo.calls if c[0] == "task")
    assert all(name in task for name in ("Lead manbasi", "Xizmat", "Uchrashuv formati", "Sotuvchi"))


@pytest.mark.parametrize("item", [
    _item(["Savdo"], "bizda katta doʻkon bor"),  # dalil suhbatda yoʻq
    _item(["Kosmos"], "o'quv markazimiz bor"),  # variant roʻyxatda yoʻq
    _item(["Savdo"], "o'quv markazimiz bor", 0.5),  # ishonch past
    _item(["Savdo", "Ta’lim"], "o'quv markazimiz bor"),  # bitta tanlovli maydonga ikkita
    _item([], "o'quv markazimiz bor"),
    _item(["Savdo"], "markazimiz"),
    _item(["Savdo"], None),
    "Savdo", None,
])
def test_ungrounded_values_are_rejected(item):
    assert _parse({"maydonlar": {str(SOHA): item}}).actions == []


@pytest.mark.parametrize("data", [None, [], {"maydonlar": []}, {"maydonlar": None, "uchrashuv_otdi": "ha"}])
def test_malformed_answer_is_ignored(data):
    assert _parse(data) == rf.Extraction()


def test_brand_name_must_be_spoken():
    spoken = {"maydonlar": {str(cfg.FIELD_BRAND_NAME): _item(["Bilim Plus"], "nomi Bilim Plus")}}
    assert _parse(spoken).actions == [FieldFillAction(cfg.FIELD_BRAND_NAME, "Bilim Plus")]
    invented = {"maydonlar": {str(cfg.FIELD_BRAND_NAME): _item(["Acme"], "nomi Bilim Plus")}}
    assert _parse(invented).actions == []


def test_quiet_client_gets_no_task(monkeypatch):
    amo = Amo(tags=("Tinch qoʻyilsin",))
    _run(monkeypatch, amo, data={"maydonlar": {}})
    assert not [c for c in amo.calls if c[0] == "task"]
    assert ("status", 5, cfg.STATUS_UCHRASHUV) in amo.calls


def test_filled_fields_are_not_asked_or_overwritten(monkeypatch):
    amo = Amo(fields={SOHA: "Savdo"})
    _, router = _run(monkeypatch, amo)
    assert f'"{SOHA}"' not in router.prompts[0]
    assert not [c for c in amo.calls if c[1] == SOHA]


def test_seller_edit_during_analysis_is_kept(monkeypatch):
    filled = [{"field_id": SOHA, "values": [{"value": "Savdo"}]}]
    amo = Amo(later={"custom_fields_values": filled})
    _run(monkeypatch, amo)
    assert not [c for c in amo.calls if c[1] == SOHA]


@pytest.mark.parametrize("status", [cfg.STATUS_WON, cfg.STATUS_LOST])
def test_lead_closed_during_analysis_is_untouched(monkeypatch, status):
    amo = Amo(later={"status_id": status})
    _run(monkeypatch, amo)
    assert amo.calls == []


@pytest.mark.parametrize("outcome", ["qayta_qongiroq", "oylab_koradi"])
def test_clear_need_moves_to_qualification(monkeypatch, outcome):
    amo = Amo()
    _run(monkeypatch, amo, natija=outcome)
    assert ("status", 5, cfg.STATUS_KVALIFIKATSIYA) in amo.calls


def test_meeting_format_needs_an_agreed_meeting(monkeypatch):
    amo = Amo()
    _, router = _run(monkeypatch, amo, natija="qayta_qongiroq")
    assert f'"{FORMAT}"' not in router.prompts[0]
    assert not [c for c in amo.calls if c[1] == FORMAT]


def test_callback_without_need_stays(monkeypatch):
    amo = Amo(fields={SERVICE: "Logo"})  # reklama formasidan kelgan xizmat ehtiyoj dalili emas
    _run(monkeypatch, amo, data={"maydonlar": {}}, natija="qayta_qongiroq")
    assert not [c for c in amo.calls if c[0] in ("status", "task")]


def test_held_meeting_moves_to_real_meeting(monkeypatch):
    amo = Amo(status=cfg.STATUS_UCHRASHUV)
    said = "Mijoz: Kecha ofisingizda uchrashgan edik, o'ylab ko'ramiz."
    data = {"maydonlar": {}, "uchrashuv_otdi": {"dalil": "kecha ofisingizda uchrashgan edik", "ishonch": 0.9}}
    _run(monkeypatch, amo, data=data, transcript=said, natija="oylab_koradi")
    assert ("status", 5, cfg.STATUS_REAL_UCHRASHUV) in amo.calls


def test_stage_five_lead_can_reach_closing():
    lead = {"status_id": cfg.STATUS_REAL_UCHRASHUV}
    actions = CrmActionPlanner({}, cfg.STAGE_RULES).plan({"natija": "tolov_kelishildi", "natija_ishonch": 0.9}, lead)
    assert actions == [StageAction(cfg.STATUS_REAL_UCHRASHUV, cfg.STATUS_KELISHUV_YOPISH)]


def test_llm_failure_still_moves_stage(monkeypatch):
    amo = Amo()
    _run(monkeypatch, amo, data=RuntimeError("limit"))
    assert ("status", 5, cfg.STATUS_UCHRASHUV) in amo.calls


def test_non_sales_talk_skips_llm(monkeypatch):
    _, router = _run(monkeypatch, Amo(), rubrik_amal_qiladi=False, natija="aniqlanmadi")
    assert router.prompts == []


def test_dry_run_writes_nothing(monkeypatch):
    amo = Amo()
    result, _ = _run(monkeypatch, amo, state={"crm_automation:dry_run": "on"})
    assert amo.calls == [] and len(result.audit_ids) == 7


def test_two_seller_tags_are_ambiguous():
    lead = {"_embedded": {"tags": [{"name": "Tetamura"}, {"name": "Sigmona"}]}}
    actions = rf.actions_from_tags(rf.parse_required_fields(RAW), lead)
    assert not [a for a in actions if isinstance(a, EnumFillAction) and a.field_id == cfg.FIELD_SELLER]
