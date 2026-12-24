"""Hardening unit tests for phone_hunter alert_store, seller_notify, and reply handler."""
from __future__ import annotations

import asyncio
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from src.database_pool import DatabasePool
from src.handlers import missing_phone_reply
from src.services.core.crm.phone_hunter import alert_store, seller_notify
from src.services.core.crm.phone_hunter.amo_binder import BindResult


def _make_pool(db_path: Path) -> DatabasePool:
    """Create an isolated `DatabasePool` instance backed by a temp libsql file."""
    pool = object.__new__(DatabasePool)
    pool.url = str(db_path)
    pool.auth_token = ""
    pool._connection = None
    pool._circuit_open_until = 0
    pool.initialized = True
    return pool


@pytest.fixture
def pool(tmp_path: Path):
    dbp = _make_pool(tmp_path / "hardening.db")
    try:
        yield dbp
    finally:
        dbp.close()


@pytest.fixture
def _daytime():
    with patch("src.services.core.crm.phone_hunter.seller_notify.is_quiet_hours", return_value=False):
        yield


@pytest.mark.asyncio
async def test_direct_reply_without_prior_alert_creates_claim_and_blocks_duplicate(pool: DatabasePool):
    state1, tok1 = await alert_store.claim_reply_lease(pool, 777001, now_ts=1000, stale_sec=120)
    assert state1 == "claimed" and tok1

    state2, tok2 = await alert_store.claim_reply_lease(pool, 777001, now_ts=1010, stale_sec=120)
    assert state2 == "already_claiming" and tok2 == ""

    await alert_store.release_reply_claim(pool, 777001, claim_token="stale_wrong_token", now_ts=1015)
    state3, _ = await alert_store.claim_reply_lease(pool, 777001, now_ts=1020, stale_sec=120)
    assert state3 == "already_claiming"

    # Stale/tokenless calls must not override active claim, nor insert when missing; expired claiming recovers cleanly.
    assert await alert_store.mark_phone_resolved(pool, 777099, "+998900000000", claim_token="ghost_tok", now_ts=1021) is False
    assert await alert_store.get_alert_row(pool, 777099) is None
    assert await alert_store.record_seller_prompt(
        pool, lead_id=777099, lead_name="Ghost", seller_key="sigmona", tg_chat_id=-1001, tg_topic_id=2, prompt_msg_id=9, claim_token="ghost_tok", now_ts=1021
    ) is False
    assert await alert_store.get_alert_row(pool, 777099) is None

    assert await alert_store.mark_phone_resolved(pool, 777001, "+998900000000", now_ts=1021) is False
    assert await alert_store.mark_phone_resolved(pool, 777001, "+998900000000", claim_token="stale_tok", now_ts=1022) is False
    # After 120s expiry, pending_alert_lead_ids, prompt claim, and tokenless scanner recover stale claiming row.
    _, tok_exp = await alert_store.claim_reply_lease(pool, 777010, now_ts=1000, stale_sec=120)
    assert tok_exp
    assert 777010 not in await alert_store.pending_alert_lead_ids(pool, now_ts=1050, stale_sec=120)
    assert 777010 in await alert_store.pending_alert_lead_ids(pool, now_ts=1130, stale_sec=120)
    tok_reprompt = await alert_store.try_claim_prompt_lease(
        pool, lead_id=777010, lead_name="Stale", seller_key="sigmona", tg_chat_id=-1001, tg_topic_id=2, now_ts=1130, stale_sec=120
    )
    assert tok_reprompt is not None
    assert await alert_store.mark_phone_resolved(pool, 777010, "+998900001029", now_ts=1135, stale_sec=120) is True
    assert await alert_store.mark_phone_resolved(pool, 777001, "+998901112233", claim_token=tok1, now_ts=1025) is True
    assert await alert_store.mark_phone_resolved(pool, 777001, "+998900001037", claim_token=tok1, now_ts=1026) is False
    state4, _ = await alert_store.claim_reply_lease(pool, 777001, now_ts=1030, stale_sec=120)
    assert state4 == "already_resolved"


@pytest.mark.asyncio
async def test_record_seller_prompt_ownership_and_history_pruning(pool: DatabasePool):
    await alert_store.ensure_alert_schema(pool)
    old_ts = int(time.time()) - 35 * 86400
    await pool.execute(
        "INSERT INTO missing_phone_prompt_msgs (tg_chat_id, prompt_msg_id, lead_id, created_at) VALUES (?, ?, ?, ?)",
        [-1001, 11, 999999, old_ts],
    )
    await pool.commit()

    # Claim token mismatch cannot overwrite newer prompt lease.
    tok_b = await alert_store.try_claim_prompt_lease(
        pool, lead_id=777002, lead_name="New", seller_key="omeganzerin", tg_chat_id=-1001, tg_topic_id=3, now_ts=1000
    )
    assert tok_b is not None
    assert await alert_store.record_seller_prompt(
        pool, lead_id=777002, lead_name="Stale", seller_key="sigmona",
        tg_chat_id=-1001, tg_topic_id=2, prompt_msg_id=499, now_ts=1005, claim_token="tok_old",
    ) is False
    row_b = await alert_store.get_alert_row(pool, 777002)
    assert row_b is not None and row_b["seller_key"] == "omeganzerin"

    state, tok_r = await alert_store.claim_reply_lease(pool, 777002, now_ts=2000)
    assert state == "claimed"
    await alert_store.record_seller_prompt(
        pool, lead_id=777002, lead_name="Test", seller_key="sigmona",
        tg_chat_id=-1001, tg_topic_id=2, prompt_msg_id=501, now_ts=int(time.time()),
    )
    row = await alert_store.get_alert_row(pool, 777002)
    assert row is not None and row["status"] == "claiming"
    assert await pool.execute("SELECT * FROM missing_phone_prompt_msgs WHERE prompt_msg_id = 11") == []

    assert await alert_store.mark_phone_resolved(pool, 777002, "+998901234567", claim_token=tok_r, now_ts=2050) is True
    await alert_store.record_seller_prompt(
        pool, lead_id=777002, lead_name="Test", seller_key="sigmona",
        tg_chat_id=-1001, tg_topic_id=2, prompt_msg_id=502, now_ts=2060,
    )
    resolved_row = await alert_store.get_alert_row(pool, 777002)
    assert resolved_row is not None and resolved_row["status"] == "resolved"
    assert await alert_store.try_claim_prompt_lease(
        pool, lead_id=777002, lead_name="Test", seller_key="omeganzerin", tg_chat_id=-1001, tg_topic_id=3, now_ts=3000
    ) is None


@pytest.mark.asyncio
async def test_prompt_lease_blocks_overlap_recovers_crash_and_resets_cooldown_on_reassign(pool: DatabasePool):
    tok_a = await alert_store.try_claim_prompt_lease(
        pool, lead_id=777003, lead_name="Lead", seller_key="unassigned", tg_chat_id=-1001, tg_topic_id=None, now_ts=1000
    )
    assert tok_a is not None
    await alert_store.record_seller_prompt(
        pool, lead_id=777003, lead_name="Lead", seller_key="unassigned",
        tg_chat_id=-1001, tg_topic_id=None, prompt_msg_id=10, now_ts=1001, claim_token=tok_a,
    )
    # Reassignment within cooldown claims cleanly; if send deterministically fails, new seller can retry immediately.
    tok_b = await alert_store.try_claim_prompt_lease(
        pool, lead_id=777003, lead_name="Lead", seller_key="omeganzerin", tg_chat_id=-1001, tg_topic_id=3, now_ts=1010
    )
    assert tok_b is not None
    assert await alert_store.try_claim_prompt_lease(
        pool, lead_id=777003, lead_name="Lead", seller_key="sigmona", tg_chat_id=-1001, tg_topic_id=2, now_ts=1015
    ) is None
    await alert_store.release_prompt_slot(pool, 777003, claim_token=tok_b, now_ts=1016)
    tok_c = await alert_store.try_claim_prompt_lease(
        pool, lead_id=777003, lead_name="Lead", seller_key="omeganzerin", tg_chat_id=-1001, tg_topic_id=3, now_ts=1020
    )
    assert tok_c is not None and tok_c != tok_b

    # Old attempt with tok_a must not wipe tok_c's lease.
    await alert_store.release_prompt_slot(pool, 777003, claim_token=tok_a, now_ts=1022)
    row = await alert_store.get_alert_row(pool, 777003)
    assert row is not None and row["prompt_claim_token"] == tok_c


@pytest.mark.asyncio
async def test_ensure_alert_schema_migrates_concurrently_and_handles_same_url_reconnect(tmp_path: Path):
    db_file = tmp_path / "legacy.db"
    p = _make_pool(db_file)
    await p.execute(
        """CREATE TABLE missing_phone_alerts (
            lead_id INTEGER PRIMARY KEY, lead_name TEXT NOT NULL, seller_key TEXT NOT NULL,
            tg_chat_id INTEGER, tg_topic_id INTEGER, prompt_msg_id INTEGER, tg_username TEXT,
            task_created INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'pending',
            reminded_at INTEGER NOT NULL DEFAULT 0, resolved_phone TEXT,
            created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
        )""",
        [],
    )
    await p.commit()
    p2 = _make_pool(db_file)
    await asyncio.gather(alert_store.ensure_alert_schema(p), alert_store.ensure_alert_schema(p2))
    cols = {r["name"] for r in await p.execute("PRAGMA table_info(missing_phone_alerts)")}
    assert {"prompt_claim_token", "prompt_claim_until", "reply_claim_token"} <= cols

    # Replacing underlying connection under the SAME URL triggers DDL cleanly on empty DB file.
    p2.close()
    p.close()
    db_file.unlink()
    await alert_store.ensure_alert_schema(p)
    tables = {r["name"] for r in await p.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"missing_phone_alerts", "missing_phone_prompt_msgs"} <= tables
    p.close()


@pytest.mark.asyncio
async def test_timeout_backoff_persist_fail_and_task_lookup_dedup(pool: DatabasePool, _daytime):
    crm = SimpleNamespace(subdomain="jonbranding", create_task=AsyncMock(return_value=True))
    bot = SimpleNamespace(send_message=AsyncMock(side_effect=TimeoutError("tg timeout")))

    before_ts = int(time.time())
    with pytest.raises(TimeoutError):
        await seller_notify.notify_assigned_seller(
            bot_runtime=bot, crm=crm, db_pool=pool, lead={"id": 777004, "name": "Timeout Lead"},
            seller_key="sigmona", tg_username="client_u",
        )
    after_ts = int(time.time())
    row = await alert_store.get_alert_row(pool, 777004)
    assert row is not None
    assert before_ts + alert_store.AMBIGUOUS_SEND_BACKOFF_SEC <= int(row["prompt_claim_until"]) <= after_ts + alert_store.AMBIGUOUS_SEND_BACKOFF_SEC
    assert crm.create_task.await_count == 0

    # amoCRM 204 No Content on open-task check means zero tasks -> must create CRM task cleanly.
    crm_204 = SimpleNamespace(
        subdomain="jonbranding",
        base_url="https://jonbranding.amocrm.ru",
        _authed_request=AsyncMock(return_value=SimpleNamespace(status_code=204)),
        create_task=AsyncMock(return_value=True),
    )
    await seller_notify._create_crm_task_if_needed(crm=crm_204, db_pool=pool, lead_id=777005, seller_name="Sigmona")
    assert crm_204.create_task.await_count == 1

    # If get_lead_open_tasks fails (e.g. 500), do not risk creating a duplicate CRM task.
    crm_err = SimpleNamespace(
        subdomain="jonbranding",
        get_lead_open_tasks=AsyncMock(side_effect=RuntimeError("crm 500")),
        create_task=AsyncMock(return_value=True),
    )
    await seller_notify._create_crm_task_if_needed(crm=crm_err, db_pool=pool, lead_id=777006, seller_name="Sigmona")
    assert crm_err.create_task.await_count == 0

    # Existing open phone-hunter task skips create_task even if mark_task_created fails.
    crm_dup = SimpleNamespace(
        subdomain="jonbranding",
        get_lead_open_tasks=AsyncMock(return_value=[{"id": 1, "text": "📞 Telefon raqamini aniqlashtirib kiriting"}]),
        create_task=AsyncMock(return_value=True),
    )
    with patch.object(seller_notify, "mark_task_created", side_effect=RuntimeError("db blip")):
        await seller_notify._create_crm_task_if_needed(crm=crm_dup, db_pool=pool, lead_id=777007, seller_name="Sigmona")
    assert crm_dup.create_task.await_count == 0


@pytest.mark.asyncio
async def test_reply_handler_renews_background_lease_and_surfaces_db_error(pool: DatabasePool):
    await alert_store.ensure_alert_schema(pool)
    replies = []
    seen_updated = []

    class _Msg:
        chat = SimpleNamespace(id=-1009000001001, type="supergroup")
        from_user = SimpleNamespace(id=1, first_name="Omegan", username="omegan", is_bot=False)
        text = "#777008 +998901234567"
        caption = None
        reply_to_message = None

        async def reply(self, text, **_kwargs):
            replies.append(text)

    crm = SimpleNamespace(subdomain="jonbranding", get_lead=AsyncMock(return_value={"name": "Lead"}))
    reset_done = asyncio.Event()
    renewed_event = asyncio.Event()
    renew_calls = 0

    async def _tracked_renew(dbp, lid, *, claim_token, now_ts=None):
        nonlocal renew_calls
        if not reset_done.is_set():
            return True
        res = await alert_store.renew_reply_lease(dbp, lid, claim_token=claim_token, now_ts=now_ts)
        renew_calls += 1
        renewed_event.set()
        return res

    before_renew: list[int] = []

    async def _slow_bind(*_args, **_kwargs):
        await pool.execute("UPDATE missing_phone_alerts SET updated_at = 100 WHERE lead_id = 777008", [])
        await pool.commit()
        before_renew.append(int(time.time()))
        reset_done.set()
        await asyncio.wait_for(renewed_event.wait(), timeout=2.0)
        after = await alert_store.get_alert_row(pool, 777008)
        if after:
            seen_updated.append(int(after["updated_at"]))
        return BindResult(True, "added_to_contact", lead_id=777008, contact_id=55, phone="+998901234567")

    with (
        patch("src.database_pool.db_pool", pool),
        patch.object(missing_phone_reply, "_LEASE_RENEW_INTERVAL_SEC", 0.01),
        patch.object(missing_phone_reply, "renew_reply_lease", side_effect=_tracked_renew),
        patch.object(missing_phone_reply, "bind_phone_to_lead", side_effect=_slow_bind),
        patch.object(missing_phone_reply, "mark_phone_resolved", side_effect=RuntimeError("turso fail")) as mock_mark,
    ):
        await missing_phone_reply._process_seller_phone_submission(_Msg(), get_amocrm_client=lambda: crm, db=None)

    assert renew_calls >= 1
    assert seen_updated and before_renew[0] <= seen_updated[0] <= int(time.time())
    assert mock_mark.await_count == 2
    row = await alert_store.get_alert_row(pool, 777008)
    assert row is not None and row["status"] == "claiming"
    assert replies and "amoCRM bitimi" in replies[0] and "DB holati vaqtincha yangilanmadi" in replies[0]
