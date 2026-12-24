"""Synthetic form holds survive quota failures, backups and seller scope changes."""
import sqlite3
from contextlib import closing
from datetime import UTC, datetime

import pytest

from scripts import leadgen_backup as backup
from src.api.rbac import Principal, Role
from src.services.core.instagram import leadgen_delivery as delivery
from src.services.core.instagram import leadgen_receipts as journal
from tests.test_parallel_crm_meta_review import BASE, MID, NEXT, _check, _hunter, _snapshot
from tests.test_parallel_crm_meta_review import panel as panel


def test_conflicting_phones_stay_distinct_from_missing_and_duplicate_contact(panel):
    journal.record_missing_phone(NEXT)
    _hunter(panel, MID, "pending", age=60)
    journal.record_phone_hold(MID, "invalid_phone")
    journal.record_phone_hold(MID, "phone_conflict")
    result = _check(panel)
    assert len(result["items"]) == 2
    assert {r["reason"] for r in result["items"]} == {"missing_phone", "phone_conflict"}
    assert all(type(row["observed_at"]) is int for row in result["items"])
    assert _snapshot(panel)["meta_delivery_24h"] == {"missing_phone": 1, "phone_conflict": 1}
    delivery.save_crm_checkpoint(MID, 82)
    assert _snapshot(panel)["meta_delivery_24h"] == {"missing_phone": 1}
    journal.record_phone_hold(NEXT, "invalid_phone")
    assert _snapshot(panel)["meta_delivery_24h"] == {"invalid_phone": 1}
    journal.advance(NEXT, None, "deal_post", 77)
    assert _check(panel)["items"][0]["reason"] == "pending"
    panel.who[0] = Principal("seller", Role.SELLER, "session")
    assert panel.client.get(BASE + "/meta-receipts").status_code == 403
    assert not any(k.startswith("meta_delivery") for k in _snapshot(panel))


def test_bad_reason_cannot_be_exposed_or_replace_a_good_backup(panel, tmp_path):
    now = datetime.now(UTC)
    folder = tmp_path / "private"
    assert backup.snapshot(panel.local, folder, now) == "verified"
    journal.record_phone_hold(MID, "phone_conflict")
    assert backup.snapshot(panel.local, folder, now) == "verified"
    saved = next(folder.glob("leadgen-*.sqlite"))
    before = saved.read_bytes()
    with pytest.raises(ValueError):
        journal.record_phone_hold(MID, "synthetic.private")
    for query in ("UPDATE meta_phone_holds SET reason='synthetic.private'",
                  "DELETE FROM meta_phone_holds"):
        with closing(sqlite3.connect(panel.local)) as db, db:
            db.execute(query)
        with pytest.raises(ValueError):
            backup.snapshot(panel.local, folder, now)
        assert saved.read_bytes() == before
        result = _check(panel)
        assert "synthetic.private" not in str(result)
        if query.startswith("UPDATE"):
            assert result["missing"] == "local"


def test_hunter_retry_preserves_form_hold_and_does_not_mark_as_sent(panel):
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, patch

    from src.services.core.leads import hunter_retry

    _hunter(panel, MID, "pending", age=90000)
    journal.record_phone_hold(MID, "phone_conflict")
    writer = SimpleNamespace(_sql=panel.hunter.sql)
    stats = {"failed": 0, "retried": 0, "sent": 0}
    with patch.object(hunter_retry, "submit_checked", AsyncMock()) as submit:
        asyncio.run(hunter_retry.retry_rows(writer, 10, stats))
        submit.assert_not_awaited()
    assert not any(stats.values())
    assert asyncio.run(panel.hunter.sql("SELECT state FROM hunter_candidates")) == [{"state": "review"}]
    assert _snapshot(panel)["meta_delivery_24h"] == {"phone_conflict": 1}
    assert _check(panel)["items"][0]["reason"] == "phone_conflict"
