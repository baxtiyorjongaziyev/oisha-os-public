"""Tests for General-topic unassigned missing-phone alerts and safe reply resolution."""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Dict, List
from unittest.mock import patch

import pytest

from src.handlers.missing_phone_reply import register_missing_phone_reply_handlers
from src.services.core.crm.phone_hunter import (
    find_lead_by_prompt_msg,
    scan_and_enrich_missing_phones,
)
from src.services.core.crm.seller_field import SELLER_FIELD_ID
from tests.test_phone_hunter import FakeAmoCRM, FakePool, _RecordingRuntime


@pytest.fixture
def _daytime():
    base = "src.services.core.crm.phone_hunter."
    with patch(base + "scanner.is_quiet_hours", return_value=False), patch(
        base + "seller_notify.is_quiet_hours", return_value=False
    ):
        yield


@pytest.mark.asyncio
async def test_unassigned_missing_phone_alerts_general_topic_and_keeps_old_prompt_mapping(_daytime):
    crm, pool = FakeAmoCRM(), FakePool()
    crm.leads = {
        11: {"id": 11, "name": "DM Lead: Aziz", "status_id": 87609514, "_embedded": {"contacts": [], "tags": [{"name": "tg:@aziz_dev"}]}},
        12: {"id": 12, "name": "Call to Номер не определен (Answered)", "status_id": 87609514, "_embedded": {"contacts": [], "tags": []}},
    }
    runtime = _RecordingRuntime()

    first = await scan_and_enrich_missing_phones(
        crm, db_pool=pool, bot_runtime=runtime, max_general_alerts_per_run=1
    )
    assert first.general_prompts_sent == 1
    assert first.seller_prompts_sent == 0
    assert crm.tasks == []
    assert runtime.sent[0]["chat_id"] == -1009000001001
    assert runtime.sent[0]["message_thread_id"] is None
    assert "Sotuvchi belgilanmagan" in runtime.sent[0]["text"]

    second = await scan_and_enrich_missing_phones(
        crm, db_pool=pool, bot_runtime=runtime, max_general_alerts_per_run=5
    )
    assert second.general_prompts_sent == 1
    assert len(runtime.sent) == 2

    # Claim #11 -> seller gets notified in her topic, yet old General prompt #101 still resolves to #11.
    crm.leads[11]["_embedded"]["tags"].append({"name": "sotuvchi:Sigmona"})
    third = await scan_and_enrich_missing_phones(crm, db_pool=pool, bot_runtime=runtime)
    assert third.seller_prompts_sent == 1
    assert runtime.sent[-1]["message_thread_id"] == 2976
    assert [t["lead_id"] for t in crm.tasks] == [11]

    old_row = await find_lead_by_prompt_msg(pool, -1009000001001, 101)
    new_row = await find_lead_by_prompt_msg(pool, -1009000001001, 103)
    assert old_row is not None and old_row["lead_id"] == 11
    assert new_row is not None and new_row["lead_id"] == 11


@pytest.mark.asyncio
async def test_populated_non_standard_seller_not_sent_to_general(_daytime):
    crm, pool = FakeAmoCRM(), FakePool()
    crm.leads = {
        21: {
            "id": 21,
            "name": "DM Lead: Vip",
            "status_id": 87609514,
            "custom_fields_values": [{"field_id": SELLER_FIELD_ID, "values": [{"enum_id": 1392841, "value": "Kappanboy"}]}],
            "_embedded": {"contacts": [], "tags": []},
        }
    }
    runtime = _RecordingRuntime()
    res = await scan_and_enrich_missing_phones(crm, db_pool=pool, bot_runtime=runtime)
    assert res.general_prompts_sent == 0
    assert runtime.sent == []


@pytest.mark.asyncio
async def test_general_reply_strips_mention_blocks_duplicates_and_survives_lookup_error():
    crm, pool = FakeAmoCRM(), FakePool()
    crm.leads[59900010] = {
        "id": 59900010,
        "name": "DM Lead: Behzod",
        "status_id": 87609514,
        "_embedded": {"contacts": [], "tags": []},
    }
    registered: List[Any] = []

    class _FakeRouter:
        def register(self, handler: Any, predicate: Any) -> None:
            registered.append((handler, predicate))

    register_missing_phone_reply_handlers(
        SimpleNamespace(message=_FakeRouter()),
        get_amocrm_client=lambda: crm,
        is_admin=lambda uid: uid == 100000001,
        group_ids_getter=lambda: {-1009000001001},
    )
    handler, predicate = registered[0]
    replies: List[str] = []

    async def _reply(txt: str, **kwargs: Any) -> None:
        replies.append(txt)

    prompt_msg = SimpleNamespace(
        message_id=777,
        text="📞 Telefon raqami yoʻq sdelka — Sotuvchi belgilanmagan\n• Bitim: DM Lead: Behzod (#59900010)",
        caption=None,
    )
    msg = SimpleNamespace(
        chat=SimpleNamespace(id=-1009000001001, type="supergroup"),
        from_user=SimpleNamespace(id=100000001, is_bot=False, first_name="Baxtiyorjon", username="baxtiyorjongaziyev"),
        text="@SigmonJonbranding +998 90 123 45 67",
        caption=None,
        contact=None,
        reply_to_message=prompt_msg,
        reply=_reply,
    )
    # Force fallback path when stored prompt row exists.
    await pool.execute(
        """CREATE TABLE IF NOT EXISTS missing_phone_alerts (
            lead_id INTEGER PRIMARY KEY, lead_name TEXT NOT NULL, seller_key TEXT NOT NULL,
            tg_chat_id INTEGER, tg_topic_id INTEGER, prompt_msg_id INTEGER, tg_username TEXT,
            task_created INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'pending',
            reminded_at INTEGER NOT NULL DEFAULT 0, resolved_phone TEXT,
            created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL)""",
        [],
    )
    await pool.execute(
        "INSERT INTO missing_phone_alerts VALUES (59900010, 'DM Lead: Behzod', 'unassigned', -1009000001001, NULL, 777, '', 0, 'pending', 1, NULL, 1, 1)",
        [],
    )
    await pool.commit()

    with patch("src.database_pool.db_pool", pool):
        assert await predicate(msg) is True
        await handler(msg)
        # Second reply to already-resolved prompt must NOT add a second contact/phone.
        msg2 = SimpleNamespace(**{**msg.__dict__, "text": "+998 90 000 10 37"})
        await handler(msg2)

    linked = crm.leads[59900010]["_embedded"]["contacts"]
    assert len(linked) == 1
    created = crm.contacts[linked[0]["id"]]
    assert created["name"] == "Behzod"
    assert created["custom_fields_values"][0]["values"][0]["value"] == "+998901234567"
    assert "allaqachon kiritilgan" in replies[1]

    # Also verify get_lead error during lookup does not block binding when stored_title is empty.
    crm.leads[999001] = {"id": 999001, "name": "Test", "status_id": 87609514, "_embedded": {"contacts": []}}
    orig_get_lead = crm.get_lead
    calls = {"n": 0}

    async def _flaky_get_lead(lid: int):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("amocrm timeout")
        return await orig_get_lead(lid)

    crm.get_lead = _flaky_get_lead
    msg3 = SimpleNamespace(
        chat=SimpleNamespace(id=-1009000001001, type="supergroup"),
        from_user=SimpleNamespace(id=100000001, is_bot=False, first_name="Baxtiyorjon", username="baxtiyorjongaziyev"),
        text="#999001 +998 90 222 33 44",
        caption=None,
        contact=None,
        reply_to_message=None,
        reply=_reply,
    )
    with patch("src.database_pool.db_pool", pool):
        await handler(msg3)
    assert len(crm.leads[999001]["_embedded"]["contacts"]) == 1
