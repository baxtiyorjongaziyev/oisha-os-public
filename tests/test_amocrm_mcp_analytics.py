"""analyze_leads: one-call lead reports for the amoCRM MCP (Code Mode, filter at source)."""

import asyncio
import time

import pytest

from src.services.core.amocrm_mcp.analytics import analyze_leads
from src.services.core.amocrm_mcp.client import AmoReadError
from src.services.core.amocrm_mcp.server import AmoCRMReadService

DAY = 86400


class FakeReadClient:
    def __init__(self, pages):
        self.pages = list(pages)
        self.calls = []

    async def get(self, path, params=None):
        self.calls.append((path, params))
        if path == "/api/v4/leads/pipelines":
            return {"_embedded": {"pipelines": [{"id": 1, "name": "Sotuv", "_embedded": {
                "statuses": [{"id": 10, "name": "Yangi"}, {"id": 142, "name": "Won"},
                             {"id": 143, "name": "Lost"}]}}]}}
        return self.pages.pop(0) if self.pages else {}


def _lead(i, status=10, price=100, seller=None, tags=(), created_days_ago=1, updated_days_ago=0):
    now = int(time.time())
    lead = {"id": i, "pipeline_id": 1, "status_id": status, "price": price,
            "created_at": now - created_days_ago * DAY,
            "updated_at": now - updated_days_ago * DAY,
            "_embedded": {"tags": [{"name": t} for t in tags]}}
    if seller:
        lead["custom_fields_values"] = [{"field_name": "Sotuvchi", "values": [{"value": seller}]}]
    return lead


def _lead_calls(fake):
    return [dict(p) for path, p in fake.calls if path == "/api/v4/leads"]


def test_filters_window_at_source_and_groups_by_seller():
    first = [_lead(i, seller="Tetamura") for i in range(250)]
    second = [_lead(500, seller="Omeganzerin", status=142, price=900),
              _lead(501, tags=["sigmona"], status=143),
              _lead(502, updated_days_ago=20)]
    fake = FakeReadClient([{"_embedded": {"leads": first}}, {"_embedded": {"leads": second}}])
    before = int(time.time())
    res = asyncio.run(analyze_leads(AmoCRMReadService(fake), days=30, group_by="seller"))

    calls = _lead_calls(fake)
    assert [c["page"] for c in calls] == [1, 2]
    window = calls[0]["filter[created_at][to]"] - calls[0]["filter[created_at][from]"]
    assert window == 30 * DAY and calls[0]["filter[created_at][to]"] >= before
    assert calls[0]["limit"] == 250 and calls[0]["with"] == "tags"

    assert res["truncated"] is False and res["period"]["field"] == "created_at"
    assert res["total"]["count"] == 253 and res["total"]["won"] == 1
    assert res["won_pct"] == round(100 / 253, 1)
    g = res["groups"]
    assert list(g)[0] == "Tetamura" and g["Tetamura"]["count"] == 250
    assert g["Omeganzerin"] == {"count": 1, "open": 0, "won": 1, "lost": 0,
                                "price_sum": 900, "won_sum": 900, "stale_14d": 0}
    assert g["Sigmona"]["lost"] == 1
    assert g["belgilanmagan"]["stale_14d"] == 1
    assert "leads" not in res


def test_week_groups_are_in_time_order_and_use_the_date_field():
    leads = [_lead(1, created_days_ago=1), _lead(2, created_days_ago=15),
             _lead(3, created_days_ago=8)]
    fake = FakeReadClient([{"_embedded": {"leads": leads}}])
    res = asyncio.run(analyze_leads(AmoCRMReadService(fake), days=30, group_by="week"))
    keys = list(res["groups"])
    assert keys == sorted(keys) and all("-W" in k for k in keys)
    assert sum(b["count"] for b in res["groups"].values()) == 3


def test_closed_status_filter_and_status_names():
    fake = FakeReadClient([{"_embedded": {"leads": [_lead(1, status=142)]}}])
    res = asyncio.run(analyze_leads(AmoCRMReadService(fake), days=7, date_field="closed",
                                    group_by="status", status_id=142))
    call = _lead_calls(fake)[0]
    assert "filter[closed_at][from]" in call
    assert call["filter[statuses][0][pipeline_id]"] == 1
    assert call["filter[statuses][0][status_id]"] == 142
    assert res["groups"] == {"Won": {"count": 1, "open": 0, "won": 1, "lost": 0,
                                     "price_sum": 100, "won_sum": 100, "stale_14d": 0}}


def test_shared_won_status_without_pipeline_covers_every_pipeline():
    class TwoPipelines(FakeReadClient):
        async def get(self, path, params=None):
            if path == "/api/v4/leads/pipelines":
                self.calls.append((path, params))
                return {"_embedded": {"pipelines": [
                    {"id": 1, "name": "Sotuv", "_embedded": {"statuses": [{"id": 142, "name": "Won"}]}},
                    {"id": 2, "name": "Hamkor", "_embedded": {"statuses": [{"id": 142, "name": "Won"}]}}]}}
            return await super().get(path, params)

    fake = TwoPipelines([{"_embedded": {"leads": [_lead(1, status=142), _lead(2, status=142)]}}])
    res = asyncio.run(analyze_leads(AmoCRMReadService(fake), days=30, date_field="closed",
                                    group_by="none", status_id=142))
    call = _lead_calls(fake)[0]
    assert call["filter[statuses][0][pipeline_id]"] == 1
    assert call["filter[statuses][1][pipeline_id]"] == 2
    assert call["filter[statuses][1][status_id]"] == 142
    assert res["total"]["won"] == 2


def test_unknown_status_is_rejected():
    with pytest.raises(AmoReadError):
        asyncio.run(analyze_leads(AmoCRMReadService(FakeReadClient([])), status_id=999))


def test_none_group_has_no_groups_and_result_is_cached():
    fake = FakeReadClient([{"_embedded": {"leads": [_lead(1)]}}])
    svc = AmoCRMReadService(fake)
    res = asyncio.run(analyze_leads(svc, days=30, group_by="none"))
    assert "groups" not in res and res["total"]["count"] == 1
    n = len(fake.calls)
    assert asyncio.run(analyze_leads(svc, days=30, group_by="none")) == res
    assert len(fake.calls) == n


def test_scan_stops_at_page_cap():
    full = {"_embedded": {"leads": [_lead(i) for i in range(250)]}}
    fake = FakeReadClient([full] * 40)
    res = asyncio.run(analyze_leads(AmoCRMReadService(fake), days=30, group_by="none"))
    assert res["truncated"] is True and len(_lead_calls(fake)) == 40


@pytest.mark.parametrize("kwargs", [{"days": 0}, {"days": 400}, {"days": "x"},
                                    {"date_field": "deleted"}, {"group_by": "source"}])
def test_rejects_bad_arguments_without_calling_amocrm(kwargs):
    fake = FakeReadClient([])
    with pytest.raises(AmoReadError):
        asyncio.run(analyze_leads(AmoCRMReadService(fake), **kwargs))
    assert fake.calls == []
