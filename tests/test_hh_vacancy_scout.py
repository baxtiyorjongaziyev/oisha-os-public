from datetime import date, datetime

import httpx
import pytest

from src.schedulers.hh_vacancy_scheduler import should_run
from src.services.core.leads import hh_vacancy_scout as scout


def _item(emp_id, emp_name, title):
    return {
        "name": title,
        "alternate_url": f"https://hh.uz/vacancy/{title}",
        "employer": {"id": emp_id, "name": emp_name, "alternate_url": f"https://hh.uz/employer/{emp_id}"},
    }


def test_group_by_employer_merges_and_filters():
    items = [
        _item(1, "Rash Milk", "Grafik dizayner"),
        _item(1, "Rash Milk", "SMM"),
        _item(2, "Kadr Recruiting", "Dizayner"),
        _item(3, "Alfa", "Маркетолог"),
    ]
    leads = scout.group_by_employer(items)
    assert [lead.name for lead in leads] == ["Rash Milk", "Alfa"]
    assert len(leads[0].vacancies) == 2


def test_format_report_escapes_and_counts():
    leads = scout.group_by_employer([_item(1, "A & B", "<Dizayner>"), _item(1, "A & B", "SMM")])
    text = scout.format_report(leads)
    assert "A &amp; B" in text and "&lt;Dizayner&gt;" in text and "(+1)" in text


def test_format_report_empty():
    assert "topilmadi" in scout.format_report([])


@pytest.mark.asyncio
async def test_fetch_returns_none_on_forbidden():
    transport = httpx.MockTransport(lambda req: httpx.Response(403, json={}))
    async with httpx.AsyncClient(transport=transport) as client:
        assert await scout.fetch_vacancies(token="t", client=client) is None


@pytest.mark.asyncio
async def test_fetch_sends_token_and_area():
    seen = {}

    def handler(req):
        seen["auth"] = req.headers.get("Authorization")
        seen["area"] = req.url.params.get("area")
        return httpx.Response(200, json={"items": [_item(1, "A", "SMM")], "pages": 1})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        items = await scout.fetch_vacancies(token="tok", client=client)
    assert len(items) == 1 and seen == {"auth": "Bearer tok", "area": "97"}


def test_disabled_without_token(monkeypatch):
    monkeypatch.setenv("ENABLE_HH_SCOUT", "1")
    monkeypatch.delenv("HH_APP_TOKEN", raising=False)
    assert scout.is_enabled() is False


def test_should_run_window():
    wed_9 = datetime(2026, 12, 9, 9, 0)
    assert should_run(wed_9, None)
    assert not should_run(wed_9, date(2026, 12, 9))
    assert not should_run(datetime(2026, 12, 9, 8, 59), None)
    assert not should_run(datetime(2026, 12, 13, 9, 0), None)  # yakshanba
