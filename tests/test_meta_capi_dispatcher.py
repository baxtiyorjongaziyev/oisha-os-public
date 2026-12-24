"""Tests for CRM -> Meta CAPI live dispatcher."""
from __future__ import annotations

from types import SimpleNamespace

from src.services.core.crm.meta_capi_dispatcher import (
    build_capi_payload,
    dispatch_crm_stage_to_capi,
    map_stage_to_event,
)


def test_stage_mapping_and_skip():
    assert map_stage_to_event("Sifatli lid") == "Lead"
    assert map_stage_to_event("Uchrashuv belgilandi") == "Schedule"
    assert map_stage_to_event("Sotuv (Yopildi)") == "Purchase"
    assert map_stage_to_event("Sifatsiz / Spam") is None


def test_build_capi_payload_hashes_pii_and_sets_purchase_value():
    payload = build_capi_payload(
        lead_id=1044,
        stage="Sotuv",
        phone="+998 90 123-45-67",
        email="Client@Example.com",
        leadgen_id="99887766",
        value=5_000_000,
        event_time=1700000000,
        test_event_code="TEST123",
    )
    assert payload is not None
    assert payload["test_event_code"] == "TEST123"
    ev = payload["data"][0]
    assert ev["event_name"] == "Purchase"
    assert ev["event_id"] == "amo_1044_purchase"
    assert ev["custom_data"] == {"currency": "UZS", "value": 5000000.0}
    assert len(ev["user_data"]["ph"][0]) == 64
    assert len(ev["user_data"]["em"][0]) == 64
    assert ev["user_data"]["lead_id"] == "99887766"


def test_dispatch_skips_when_not_configured(monkeypatch):
    monkeypatch.delenv("META_PIXEL_ID", raising=False)
    monkeypatch.delenv("META_CAPI_DATASET_ID", raising=False)
    monkeypatch.delenv("META_CAPI_ACCESS_TOKEN", raising=False)
    monkeypatch.delenv("META_CAPI_ENABLED", raising=False)
    res = dispatch_crm_stage_to_capi(lead_id=1, stage="Sotuv", value=100)
    assert res == {"sent": False, "reason": "not_configured"}


def test_dispatch_respects_disabled_flag(monkeypatch):
    monkeypatch.setenv("META_CAPI_ENABLED", "0")
    monkeypatch.setenv("META_CAPI_DATASET_ID", "987654321")
    monkeypatch.setenv("META_CAPI_ACCESS_TOKEN", "tok-abc")
    res = dispatch_crm_stage_to_capi(lead_id=1, stage="Sotuv", value=100)
    assert res == {"sent": False, "reason": "disabled"}


def test_dispatch_falls_back_to_dataset_id(monkeypatch):
    monkeypatch.delenv("META_PIXEL_ID", raising=False)
    monkeypatch.setenv("META_CAPI_ENABLED", "1")
    monkeypatch.setenv("META_CAPI_DATASET_ID", "987654321")
    monkeypatch.setenv("META_CAPI_ACCESS_TOKEN", "tok-abc")
    calls = []

    def fake_post(url, *, params, json, timeout):
        calls.append((url, params, json, timeout))
        return SimpleNamespace(status_code=200)

    res = dispatch_crm_stage_to_capi(
        lead_id=77,
        stage="Sotuv",
        phone="+998901112233",
        value=2_500_000,
        post_fn=fake_post,
    )
    assert res == {"sent": True, "status_code": 200, "event_name": "Purchase"}
    assert len(calls) == 1
    assert calls[0][0].endswith("/987654321/events")


def test_dispatch_sends_when_configured(monkeypatch):
    monkeypatch.delenv("META_CAPI_ENABLED", raising=False)
    monkeypatch.setenv("META_PIXEL_ID", "123456789")
    monkeypatch.setenv("META_CAPI_ACCESS_TOKEN", "tok-abc")
    calls = []

    def fake_post(url, *, params, json, timeout):
        calls.append((url, params, json, timeout))
        return SimpleNamespace(status_code=200)

    res = dispatch_crm_stage_to_capi(
        lead_id=42,
        stage="Sifatli",
        phone="+998901112233",
        post_fn=fake_post,
    )
    assert res == {"sent": True, "status_code": 200, "event_name": "Lead"}
    assert len(calls) == 1
    assert calls[0][0].endswith("/123456789/events")
