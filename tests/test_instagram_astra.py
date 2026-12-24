import json
from unittest.mock import AsyncMock

import pytest

from src.services.core.instagram import astra_sales, comment_brain, dm_manager


@pytest.fixture
def model(monkeypatch):
    monkeypatch.setenv("INSTAGRAM_ASTRA_ENABLED", "1")
    mock = AsyncMock()
    monkeypatch.setattr(astra_sales, "generate_answer", mock)
    monkeypatch.setattr(astra_sales, "_codex_retry_at", 0.0)
    return mock


@pytest.mark.asyncio
async def test_ground_contacts(model):
    data = dict(name="Invented", phone="+998900000000", budget="400", service_request=True, serious=True)
    model.return_value = "Qaysi soha? [LEAD_DATA: " + json.dumps(data) + "]"
    raw = await dm_manager.generate_reply("Logo kerak", [], dm_manager.DMLead())
    parsed = dm_manager.parse_lead_data(raw)
    assert parsed["name"] == parsed["phone"] == parsed["budget"] == ""
    assert model.await_args.kwargs == {"instagram": True}
    assert dm_manager.can_send_reply(raw, "Qaysi soha?", [])


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", ["", "unstructured", "50% [LEAD_DATA: {}]", "https://example.org"])
async def test_hold_invalid(model, raw):
    model.return_value = raw
    reply = await dm_manager.generate_reply("Logo kerak", [], dm_manager.DMLead())
    assert not dm_manager.can_send_reply(reply, reply, [])
    assert await comment_brain.decide_comment("Logo kerak", "Test") is None


@pytest.mark.asyncio
async def test_comment_and_dialog(model):
    model.return_value = json.dumps({"tur": comment_brain.LEAD, "dm": "Qaysi soha?"})
    decision = await comment_brain.decide_comment("Logo kerak", "Test")
    assert decision.kind == comment_brain.LEAD
    model.return_value = json.dumps({"amal": "rad", "text": ""})
    assert await comment_brain.decide_dm([], "Test", False) == ("rad", "")
