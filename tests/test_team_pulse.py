"""Jonli holat: manbalar, moliya guruhi himoyasi va Hamroh javobiga ulanishi."""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from src.handlers.jamoa_hamroh import HamrohService
from src.services.core import team_pulse
from src.services.core.jamoa_ritm import HamrohBrain, JamoaConfig, JamoaStore
from src.services.core.jamoa_ritm.brain import _sanitize_hamroh_reply
from tests.test_jamoa_ritm import FakeDB

TZ = timezone(timedelta(hours=5))
NOW = datetime(2026, 1, 5, 12, 15, tzinfo=TZ)
TEAM, PROJECTS, FINANCE = -1001, -1002, -1003


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    team_pulse.reset_pulse_cache()
    for name in ("MOIZVONKI_EMAIL", "MOIZVONKI_API_KEY", "REMOTE_CHECKIN_REPS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(team_pulse, "_projects_line", lambda: "")
    monkeypatch.setattr(team_pulse, "_rep_replies", lambda now: "")
    monkeypatch.setattr(team_pulse, "projects_group_id", lambda: PROJECTS)
    yield
    team_pulse.reset_pulse_cache()


def _message(chat_id, text, replies=None):
    async def me():
        return SimpleNamespace(id=999, username="testbot")

    async def reply(answer, **_):
        replies.append(answer)

    return SimpleNamespace(
        chat=SimpleNamespace(id=chat_id),
        from_user=SimpleNamespace(id=1, is_bot=False, full_name="Ali"),
        text=text, caption=None, message_id=1, reply_to_message=None,
        bot=SimpleNamespace(me=me), reply=reply,
    )


def test_finance_group_is_never_used_as_projects_group():
    real = SimpleNamespace(PROJECTS_GROUP_ID=PROJECTS, HISOBCHI_FINANCE_GROUP_ID=FINANCE)
    clash = SimpleNamespace(PROJECTS_GROUP_ID=FINANCE, HISOBCHI_FINANCE_GROUP_ID=FINANCE)
    import importlib.util

    spec = importlib.util.find_spec("src.services.core.team_pulse")
    fresh = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fresh)
    assert fresh.projects_group_id(real) == PROJECTS
    assert fresh.projects_group_id(clash) is None


def test_active_projects_skip_closed_stages_and_foreign_rows():
    rows = [
        {"fields": {"Loyiha nomi": "Eski", "Loyiha bosqichi": "Yakunlangan"}},
        {"fields": {"Loyiha nomi": "Pauza", "Loyiha bosqichi": "Toʻxtatilgan"}},
        {"fields": {"Loyiha nomi": "Yangi", "Loyiha bosqichi": "Brief", "Start sana": "2026-01-03"}},
        {"fields": {"Loyiha nomi": "Alfa", "Loyiha bosqichi": "Ishlab chiqarish", "Start sana": "2026-01-01"}},
        {"fields": {"Loyiha nomi": "Bosqichsiz"}},
        {"fields": {"Loyihani nomi?": "Beta", "Status": "Dizayn", "Start sana": "2026-01-02"}},
        {"fields": {"Loyihani nomi?": "Yopiq", "Status": "Done"}},
        {"fields": {"Summa": 100}},
    ]
    line = team_pulse.format_active_projects(rows)
    assert line == "Airtable: 3 ta faol loyiha, eng yangilari: Yangi (Brief), Beta (Dizayn), Alfa (Ishlab chiqarish)"


@pytest.mark.asyncio
async def test_pulse_has_calls_and_projects_feed_but_no_finance(monkeypatch):
    monkeypatch.setenv("MOIZVONKI_EMAIL", "u@test")
    monkeypatch.setenv("MOIZVONKI_API_KEY", "k")
    monkeypatch.setenv("REMOTE_CHECKIN_REPS", '[{"key": "a", "name": "Aziza", "emails": [" A@test "]}]')
    monkeypatch.setattr(
        "scripts.daily_sales_calls_report.fetch_calls",
        lambda *a, **k: [
            {"user_account": "a@test", "answered": 1, "duration": 240},
            {"user_account": "a@test", "answered": 0, "duration": 0},
        ],
    )
    store = JamoaStore(FakeDB())
    ts = int(NOW.timestamp()) - 60
    await store.save_message(chat_id=PROJECTS, text="Brendbook tayyor", user_name="Ali", ts=ts)
    await store.save_message(chat_id=FINANCE, text="Maosh 1000", user_name="Vali", ts=ts)
    await store.save_message(chat_id=PROJECTS, text="[Kontakt: Mijoz +998 90 000-00-00]", user_name="Ali", ts=ts)

    pulse = await team_pulse.collect_team_pulse(store, now=NOW)

    assert "Aziza: 2 ta, 1 tasi javobli, 1 tasi 3 daqiqadan uzun" in pulse
    assert "12:14 Ali: Brendbook tayyor" in pulse
    assert "Maosh" not in pulse
    assert "[Kontakt: Mijoz [raqam]]" in pulse and "998" not in pulse


@pytest.mark.asyncio
async def test_broken_or_slow_source_does_not_break_pulse(monkeypatch):
    def boom(now):
        raise RuntimeError("tarmoq yoʻq")

    monkeypatch.setattr(team_pulse, "SOURCE_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(team_pulse, "_calls_line", boom)
    monkeypatch.setattr(team_pulse, "_projects_line", lambda: time.sleep(0.2) or "kech")
    monkeypatch.setattr(team_pulse, "_rep_replies", lambda now: "Javoblar bor")
    pulse = await team_pulse.collect_team_pulse(None, now=NOW)
    assert pulse.endswith("Javoblar bor") and "kech" not in pulse
    # Toʻliq boʻlmagan natija qisqa saqlanadi, manba tiklansa tez qaytadi.
    assert team_pulse._cache["until"] - time.monotonic() <= team_pulse.PARTIAL_TTL_SECONDS


@pytest.mark.asyncio
async def test_hamroh_answers_in_every_internal_group_and_keeps_finance_private():
    prompts, replies = [], []

    async def generate(prompt, **_):
        prompts.append(prompt)
        return "Ali brendbook ustida ishlayapti."

    async def pulse(_store):
        return "[JONLI HOLAT] Ali: brendbook"

    store = JamoaStore(FakeDB())
    cfg = JamoaConfig(group_id=TEAM, owner_id=None, ritm_enabled=False, hamroh_enabled=True)
    service = HamrohService(
        cfg, store, HamrohBrain(generate=generate, tz=TZ),
        quiet_check=lambda: False, pulse_fn=pulse, extra_group_ids={PROJECTS, FINANCE}, finance_id=FINANCE,
    )
    in_projects = _message(PROJECTS, "Oisha, kim nima qilyapti?", replies)
    await service.observe(in_projects)
    await service.observe(_message(FINANCE, "Maosh 1000"))
    assert len(await store.recent_messages(PROJECTS, 0)) == 1
    assert await store.recent_messages(FINANCE, 0) == []
    assert await service.is_for_me(in_projects) is True
    assert await service.is_for_me(_message(-9999, "Oisha, salom")) is False

    # Moliya: bot xabariga oddiy reply Hisobchiniki, ism bilan chaqiruv esa Oishaniki.
    payment_note = _message(FINANCE, "ofis ijarasi")
    payment_note.reply_to_message = SimpleNamespace(
        from_user=SimpleNamespace(id=999), text="Bu toʻlov nima uchun?", caption=None
    )
    assert await service.is_for_me(payment_note) is False
    payment_note.text = "Oisha, bu nima?"
    payment_note.reply = in_projects.reply
    payment_note.from_user.id = 2
    assert await service.is_for_me(payment_note) is True
    await service.respond(payment_note)
    assert "Bu toʻlov nima uchun?" in prompts.pop()
    assert await store.recent_messages(FINANCE, 0) == []
    replies.clear()

    ask = _message(TEAM, "Oisha, kim nima qilyapti?", replies)
    assert await service.is_for_me(ask) is True
    await service.respond(ask)
    assert "[JONLI HOLAT] Ali: brendbook" in prompts[0]
    assert replies == ["Ali brendbook ustida ishlayapti."]


def test_echoed_pulse_is_cut_from_reply():
    assert _sanitize_hamroh_reply("Javob shu.\n[JONLI HOLAT 2026-01-05 12:15]\nraqamlar") == "Javob shu."
