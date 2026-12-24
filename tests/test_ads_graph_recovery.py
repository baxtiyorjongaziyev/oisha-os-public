"""Synthetic Graph and attribution history only."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.services.core.marketing import ad_graph_cache as cache
from src.services.core.marketing import attribution_store as store
from src.services.core.marketing import meta_ads_client as graph
from src.services.core.marketing.attribution_sync import backfill_campaigns


def seed(lead, ad, campaign="", name=""):
    store.save_attribution(lead, 1, campaign, name, ad, "same-form", "2026-12-20T10:00:00")


def response(status, **payload):
    return SimpleNamespace(status_code=status, json=lambda: payload)


@pytest.fixture
def api(monkeypatch, tmp_path):
    monkeypatch.setattr(store, "_DB_PATH", tmp_path / "synthetic.sqlite")
    monkeypatch.setattr(graph.MetaAdsClient, "access_token", property(lambda _: "synthetic"))
    get = Mock()
    monkeypatch.setattr(graph.requests, "get", get)
    seed("missing", "1001")
    return get


def test_exact_history_recovers_all_rows_but_does_not_guess_by_form(api):
    seed("other", "1001")
    seed("original", "1001", "2001", "Synthetic")
    seed("unknown", "1002")
    api.return_value = response(400, error={"code": 100})
    assert backfill_campaigns(graph.MetaAdsClient().get_ad_campaign) == 2
    assert store.rows_missing_campaign() == [{"leadgen_id": "unknown", "ad_id": "1002"}]
    assert backfill_campaigns(graph.MetaAdsClient().get_ad_campaign) == 0
    api.assert_called_once()
    assert api.call_args.args[0].endswith("/1002")


def test_ambiguous_history_requires_graph_and_never_fabricates_names(api):
    seed("a", "1001", "2001", "First")
    seed("b", "1001", "2001", "Renamed")
    assert cache.known_campaign("1001") == ("2001", "")
    seed("c", "1001", "2002", "Other")
    api.return_value = response(200, campaign_id="2003", campaign={"name": "Actual"})
    assert graph.MetaAdsClient().get_ad_campaign("1001") == ("2003", "Actual")
    api.assert_called_once()


def test_cooldown_is_per_operation_and_expires(api, monkeypatch):
    clock = SimpleNamespace(time=lambda: 1000)
    monkeypatch.setattr(cache, "time", clock)
    api.return_value = response(400, error={"code": 100})
    for _ in range(2):
        assert graph.MetaAdsClient().get_ad_name("1001") is None
        assert graph.MetaAdsClient().get_ad_campaign("1001") == ("", "")
    assert api.call_count == 2
    clock.time = lambda: 1000 + 86400
    api.return_value = response(200, name="Recovered")
    assert graph.MetaAdsClient().get_ad_name("1001") == "Recovered"
    assert api.call_count == 3


@pytest.mark.parametrize("status,error", [
    (400, {"code": 100, "is_transient": True}),
    (429, {"code": 100}),
    (400, {"code": 190}),
    (503, {"code": 2}),
])
def test_other_graph_errors_remain_retryable(api, status, error):
    api.side_effect = [response(status, error=error), response(200, campaign_id="2003")]
    client = graph.MetaAdsClient()
    assert client.get_ad_campaign("1001") == ("", "")
    assert client.get_ad_campaign("1001") == ("2003", "")


def test_new_evidence_wins_even_during_cooldown(api):
    api.return_value = response(400, error={"code": 100})
    assert backfill_campaigns(graph.MetaAdsClient().get_ad_campaign) == 0
    seed("new", "1001", "2004", "New")
    assert backfill_campaigns(graph.MetaAdsClient().get_ad_campaign) == 1
    api.assert_called_once()


@pytest.mark.parametrize("changed_ad,campaign", [("1001", "2004"), ("1003", "")])
def test_late_backfill_never_overwrites_refreshed_lead(api, changed_ad, campaign):
    def resolve(_):
        seed("missing", changed_ad, campaign)
        return "2001", "Stale"

    assert backfill_campaigns(resolve) == 0
    with store._connection() as conn:
        row = conn.execute("SELECT ad_id, campaign_id FROM lead_attribution").fetchone()
    assert tuple(row) == (changed_ad, campaign)


def test_placeholder_ad_can_never_prove_a_campaign(api):
    seed("placeholder", "000", "2001", "Synthetic")
    assert cache.known_campaign("000") is None
