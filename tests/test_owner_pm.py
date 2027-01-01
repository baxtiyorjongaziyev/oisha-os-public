"""Synthetic project records and Telegram updates only."""

import re
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from src.services.core import owner_pm as pm
from src.services.core.airtable import pm_board as board
from src.services.core.dispatcher.builder import build_admin_aiogram_dispatcher

NOW = datetime(2027, 1, 1, 12, 30)
BASE = "appSynthetic00000"
LEAD = "recSynthetic00000"
STAGE = "Jarayon bosqichi (V2)"


def row(n, end="", stage="Ish jarayonida", **extra):
    fields = {"Loyiha nomi": f"Demo {n}", STAGE: stage, "END sana": end, "PM": [LEAD]}
    return {"id": f"rec{n:014d}", "fields": {**fields, **extra}}


def setup(monkeypatch, rows, output="{}"):
    cards = board.projects(rows, {LEAD: "Sinov"}, BASE, NOW.date())
    monkeypatch.setattr(pm, "load_board", AsyncMock(return_value=(NOW, cards)))
    ai = AsyncMock(return_value=SimpleNamespace(text=output))
    monkeypatch.setattr(pm, "get_free_ai_router", lambda: SimpleNamespace(generate_text=ai))
    return ai


async def test_status_deadlines_and_review_are_disjoint(monkeypatch):
    setup(monkeypatch, [
        row(1, "2026-12-31"), row(2, "2027-01-01"), row(3, "2027-01-02"),
        row(4, PM=[]), row(5, "2026-10-01", "Yakunlangan"), row(6, stage="Pauza"),
        row(7, stage=""), row(8, "2026-10-01", **{"Loyiha bosqichi": "Yakunlangan"}),
    ])
    result = await pm.run("")
    assert result.success and result.sent_count == 0
    text = result.raw["text"]
    assert "Faol 4" in text and "kechikkan 1" in text and "bugun 1" in text
    assert "muddatsiz 1" in text and "PMsiz 1" in text and "tekshirish kerak 2" in text
    assert "Sinov" in text and "Demo 5" not in text and "Demo 8" not in text
    assert "01.01.2027 12:30" in text and "1 kun" in text
    links = re.findall(r'<a href="([^"]+)">', text)
    assert links[0] == f"https://airtable.com/{BASE}/{board.PROJECTS_TABLE_ID}/{row(1)['id']}"
    assert len(links) == 4
    assert "Demo 8" in (await pm.run("tekshir")).raw["text"]
    assert "Demo 2" in (await pm.run("bugun")).raw["text"]
    assert "Demo 2" not in (await pm.run("kechikkan")).raw["text"]


async def test_finds_project_outside_shortlist_fallback_stage_and_safe_render(monkeypatch):
    extra = {"Loyiha bosqichi": "Ishlab chiqarish", "Loyiha nomi": "Togʻ <x>",
             "Keyingi qadam": "Eskiz & rang", "Loyiha ID": "ZZ-54"}
    ai = setup(monkeypatch, [row(n) for n in range(14)] + [row(91, stage="", **extra)])
    text = (await pm.run("Tog‘")).raw["text"]
    assert "Togʻ &lt;x&gt;" in text and "Eskiz &amp; rang" in text and "ZZ-54" in text
    assert "Ishlab chiqarish" in text and "Demo " not in text
    assert "Tog" not in str(ai.await_args) and "Eskiz" not in str(ai.await_args)
    assert "Sinov" not in str(ai.await_args) and "recSynthetic" not in str(ai.await_args)
    assert "ZZ-54" in (await pm.run("zz-54")).raw["text"]
    assert "topilmadi" in (await pm.run("nomavjud")).raw["text"]


async def test_planner_uses_only_eligible_advice(monkeypatch):
    ai = setup(monkeypatch, [row(1, "2027-01-01", "Mijozda / feedback")], '{"1":"feedback"}')
    text = (await pm.run("")).raw["text"]
    ai.assert_awaited_once()
    assert "AI tavsiyasi" in text and "fikr" in text
    ai.return_value.text = '{"1":"<b>sent</b>"}'
    text = (await pm.run("")).raw["text"]
    assert "sent" not in text and "AI tavsiyasi" not in text
    ai.side_effect = TimeoutError()
    assert "Demo 1" in (await pm.run("")).raw["text"]


async def test_actionable_filters_and_pagination(monkeypatch):
    rows = [row(n, "2026-11-01") for n in range(1, 12)]
    rows += [row(12, PM=[]), row(13, PM=["recUnresolved0000"], **{"Tasdiq kutilayotgan ish": "Eskiz"})]
    setup(monkeypatch, rows)
    first = (await pm.run("qaysi loyihalar kechikyapti?")).raw["text"]
    assert "/pm kechikkan 2" in first and "Demo 12" not in first
    assert "Demo 6" in (await pm.run("kechikkan 2")).raw["text"]
    assert "Demo 12" in (await pm.run("masʼulsiz")).raw["text"]
    assert "Demo 13" not in (await pm.run("masʼulsiz")).raw["text"]
    pending = (await pm.run("tasdiq")).raw["text"]
    assert "Eskiz" in pending and "aniqlanmadi" in pending and "recUnresolved" not in pending
    assert pending == (await pm.run("tasdiq kutilayotgan loyihalar")).raw["text"]
    assert "Muddati bugun" in (await pm.run("bugun topshirilayotgan loyihalar")).raw["text"]
    assert first == (await pm.run("Muddati oʻtgan loyihalar")).raw["text"]
    assert "Demo 12" in (await pm.run("Demo 12")).raw["text"]
    assert "Demo 1" in (await pm.run("Sinov")).raw["text"]


async def test_real_dispatch_path_and_board_fetch(monkeypatch):
    api = Mock(base_id=BASE)
    api._request.side_effect = [
        page({"records": [row(1, "2026-12-30", **{"Muhim darajasi": "🔴"})]}),
        page({"records": [{"id": LEAD, "fields": {"Ism": "Demo PM"}}]}),
    ]
    monkeypatch.setattr(board, "AirtableSync", lambda: api)
    monkeypatch.setattr(board, "get_local_now", lambda: NOW)
    ai = AsyncMock(return_value=SimpleNamespace(text='{"1":"delay"}'))
    monkeypatch.setattr(pm, "get_free_ai_router", lambda: SimpleNamespace(generate_text=ai))
    dp = build_admin_aiogram_dispatcher(owner_id=1, get_role=lambda _: None, get_role_name=str,
                                       is_admin=lambda _: True, get_today_stats=AsyncMock(), cached_crm_audit={})
    message = dm("/pm")
    await dp.message.trigger(message)
    text = message.answer.await_args.args[0]
    assert "Demo PM" in text and "AI tavsiyasi" in text and "2 kun kechikkan" in text
    assert api._request.call_count == 2 and all(c.args[0] == "GET" for c in api._request.call_args_list)
    assert "🔴" in text


async def test_readonly_help_and_safe_ai_fallback(monkeypatch):
    ai = setup(monkeypatch, [row(1, "2027-01-02"), row(2, stage="Pauza")], '{"1":"delay"}')
    assert "yordam" not in (await pm.run("help")).raw["text"]
    pm.load_board.assert_not_awaited()
    text = (await pm.run("ertaga")).raw["text"]
    assert "AI tavsiyasi" not in text and "Kechikish" not in text
    assert "Pauza" in (await pm.run("izla Demo 2")).raw["text"]
    ai.assert_awaited_once()


async def test_unavailable_source_never_reports_zero(monkeypatch):
    monkeypatch.setattr(pm, "load_board", AsyncMock(side_effect=RuntimeError("private")))
    result = await pm.run("")
    assert not result.success and result.status == "source_unavailable"
    assert "private" not in str(result) and "Faol 0" not in str(result)


def page(data):
    return httpx.Response(200, json=data, request=httpx.Request("GET", "https://example.org"))


def test_full_pagination_only_reads_requested_fields():
    api = Mock()
    api._request.side_effect = [page({"records": [row(1)], "offset": "x"}), page({"records": [row(2)]})]
    assert len(board.fetch(api, board.PROJECTS_TABLE_ID, board.FIELDS)) == 2
    call = api._request.call_args
    assert call.args[0] == "GET" and call.kwargs["params"]["offset"] == "x"
    assert "Kelishilgan narx" not in str(call)


@pytest.mark.parametrize("rows", [[], [row(1)]])
async def test_successful_empty_project_or_team_table(monkeypatch, rows):
    api = Mock(base_id=BASE)
    api._request.side_effect = [page({"records": rows}), page({"records": []})]
    monkeypatch.setattr(board, "AirtableSync", lambda: api)
    monkeypatch.setattr(pm, "_plan", AsyncMock(return_value={}))
    result = await pm.run("")
    assert result.success
    assert f"Faol {len(rows)}" in result.raw["text"]
    if rows:
        assert "ismi aniqlanmadi" in result.raw["text"]
    else:
        assert api._request.call_count == 1


def test_empty_first_page_with_cursor_is_not_a_complete_board():
    api = Mock()
    api._request.return_value = page({"records": [], "offset": "next"})
    with pytest.raises(ValueError):
        board.fetch(api, board.PROJECTS_TABLE_ID, board.FIELDS)


@pytest.mark.parametrize("last", [
    {"records": [row(2)], "offset": "x"}, {"records": [row(1)]},
    {"records": [{"id": "bad"}]}, {"records": []}, {"error": "invalid"},
])
def test_bad_page_is_not_a_partial_board(last):
    api = Mock()
    api._request.side_effect = [page({"records": [row(1)], "offset": "x"}), page(last)]
    with pytest.raises((ValueError, RuntimeError)):
        board.fetch(api, board.PROJECTS_TABLE_ID, board.FIELDS)


def dm(text="/pm"):
    return SimpleNamespace(text=text, from_user=SimpleNamespace(id=1, is_bot=False),
                           chat=SimpleNamespace(id=1, type="private"), answer=AsyncMock())


async def test_dispatcher_only_handles_direct_owner_pm(monkeypatch):
    setup(monkeypatch, [row(1)])
    dp = build_admin_aiogram_dispatcher(owner_id=1, get_role=lambda _: None, get_role_name=str,
                                       is_admin=lambda _: True, get_today_stats=AsyncMock(), cached_crm_audit={})
    route = next(h for h in dp.message.handlers if h.callback.__name__ == "owner_pm")
    for bad in [dm("/pm_coach"), dm("/pm@thirdbot"), dm("Eslatma yozing"), dm("PM haqida")]:
        assert not (await route.check(bad))[0]
    for key, value in [("forward_origin", True), ("business_connection_id", "b"),
                       ("chat", SimpleNamespace(id=1, type="group")),
                       ("chat", SimpleNamespace(id=2, type="private")),
                       ("from_user", SimpleNamespace(id=2, is_bot=False))]:
        bad = dm()
        setattr(bad, key, value)
        assert not (await route.check(bad))[0]
    for text in ["/pm", "/pm@jonairobot bugun", "PM, qaysi loyihalar kechikyapti?"]:
        message = dm(text)
        assert (await route.check(message))[0]
        await route.callback(message)
        assert message.answer.await_args.kwargs["protect_content"] is True
