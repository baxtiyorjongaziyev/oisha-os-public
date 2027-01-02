"""Synthetic CRM pages. No external calls or live data."""
import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from scripts import safe_crm_drive_sync as sync
from src.services.core.crm import drive_oauth_onboarding as oauth


def page(items, more=False):
    return Mock(status_code=200, json=lambda: {
        "_embedded": {"notes": items},
        "_links": {"next": {"href": "unused"}} if more else {},
    })


@pytest.fixture
def poll(monkeypatch, tmp_path):
    amo = Mock(base_url="https://example.amocrm.ru", last_error=None)
    amo.get_leads = AsyncMock(return_value=[{"id": i} for i in range(1, 101)])
    amo._request_with_auth = AsyncMock()
    automation = Mock()
    automation.stage_lead = AsyncMock(return_value={"copied": 0, "skipped": 0, "missing": 1, "errors": 0})
    token = tmp_path / "stub"
    token.touch()
    monkeypatch.setattr(oauth, "token_path", lambda: token)
    monkeypatch.setattr(oauth, "expected_email", lambda: "test@example.com")
    monkeypatch.setattr(sync, "settings", SimpleNamespace(GDRIVE_OFFLOAD_FOLDER_ID="root", GSHEET_CREDS_FILE=""))
    monkeypatch.setattr(sync, "GoogleDriveSync", Mock())
    monkeypatch.setattr(sync, "check_drive_access", AsyncMock())
    monkeypatch.setattr(sync, "AmoCRMSync", lambda: amo)
    monkeypatch.setattr(sync, "SafeCRMDriveAutomation", lambda *_: automation)
    monkeypatch.setattr(sys, "argv", ["sync", "--recent", "100", "--stage-existing"])
    for key in ("GDRIVE_AUTH_MODE", "GDRIVE_OAUTH_TOKEN_FILE", "GDRIVE_EXPECTED_EMAIL"):
        monkeypatch.setenv(key, "")
    return amo, automation


def test_poll_reads_only_candidates_in_scope_across_pages(poll):
    amo, automation = poll
    amo._request_with_auth.side_effect = [
        page([{"id": 1, "entity_id": 55, "note_type": "attachment"}], more=True),
        page([{"id": 2, "entity_id": 55, "note_type": "file"},
              {"id": 3, "entity_id": 102, "note_type": "attachment"}]),
    ]
    asyncio.run(sync.main())
    automation.stage_lead.assert_awaited_once_with(55)
    assert amo._request_with_auth.await_count == 2
    assert amo._request_with_auth.await_args.kwargs["params"]["page"] == 2
    for request in amo._request_with_auth.await_args_list:
        params = request.kwargs["params"]
        assert {v for k, v in params.items() if k.startswith("filter[entity_id]")} == set(range(1, 101))


@pytest.mark.parametrize("invalid", [
    Mock(status_code=503),
    Mock(status_code=200, json=dict),
    page([{"id": 2, "entity_id": 55, "note_type": "common"}]),
    page([{"id": 1, "entity_id": 55, "note_type": "attachment"}]),
])
def test_partial_index_never_stages_or_reports_success(poll, invalid):
    amo, automation = poll
    amo._request_with_auth.side_effect = [
        page([{"id": 1, "entity_id": 55, "note_type": "attachment"}], more=True), invalid,
    ]
    with pytest.raises(SystemExit) as failed:
        asyncio.run(sync.main())
    assert failed.value.code == 2
    automation.stage_lead.assert_not_awaited()


def test_empty_index_saves_all_detail_requests(poll):
    amo, automation = poll
    amo._request_with_auth.return_value = Mock(status_code=204)
    asyncio.run(sync.main())
    automation.stage_lead.assert_not_awaited()
    amo._request_with_auth.assert_awaited_once()


def test_daily_counts_all_leads_but_rechecks_only_matches(poll, monkeypatch, caplog):
    amo, automation = poll
    monkeypatch.setattr(sys, "argv", ["sync", "--all-existing", "--stage-existing"])
    amo._request_with_auth.side_effect = [
        Mock(status_code=200, json=lambda: {"_embedded": {"leads": [{"id": 7}, {"id": 8}]}}),
        page([{"id": 2, "entity_id": 7, "note_type": "attachment"}]),
    ]
    with caplog.at_level("INFO"):
        asyncio.run(sync.main())
    automation.stage_lead.assert_awaited_once_with(7)
    assert "Tekshirilgan bitimlar: 2" in caplog.text
    assert "Xatolar: 0" in caplog.text


def test_page_cap_falls_back_only_for_busy_batch(poll, monkeypatch):
    amo, automation = poll
    monkeypatch.setattr(sys, "argv", ["sync", "--recent", "101", "--stage-existing", "--max-pages", "1"])
    amo.get_leads.return_value.append({"id": 101})
    amo._request_with_auth.side_effect = [
        Mock(status_code=204),
        page([{"id": 9, "entity_id": 101, "note_type": "attachment"}], more=True),
    ]
    asyncio.run(sync.main())
    automation.stage_lead.assert_awaited_once_with(101)
    assert amo._request_with_auth.await_args.kwargs["params"]["filter[entity_id][0]"] == 101


def test_direct_cli_retries_the_same_index_page(poll, monkeypatch):
    amo, automation = poll
    pause = AsyncMock()
    monkeypatch.setattr(asyncio, "sleep", pause)
    amo._request_with_auth.side_effect = [
        Mock(status_code=429, headers={"Retry-After": "65"}),
        page([{"id": 4, "entity_id": 1, "note_type": "attachment"}]),
    ]
    asyncio.run(sync.main())
    pause.assert_awaited_once_with(65)
    automation.stage_lead.assert_awaited_once_with(1)


def files(*items, more=False):
    return Mock(status_code=200, json=lambda: {
        "_embedded": {"files": list(items)},
        "_links": {"next": {"href": "unused"}} if more else {},
    })


def test_only_live_originals_reach_fresh_receipt_and_hash_gate(poll, monkeypatch):
    from src.services.core.crm import drive_delete_approvals as approvals

    amo, automation = poll
    monkeypatch.setattr(sys, "argv", ["sync", "--recent", "100", "--stage-existing", "--auto-delete-verified"])
    amo._request_with_auth.side_effect = [
        page([{"id": 4, "entity_id": 1, "note_type": "attachment"}]),
        Mock(status_code=200, json=lambda: {"drive_url": "https://drive.example.amocrm.ru"}),
        files({"uuid": "trashed", "is_trashed": True}, more=True),
        files({"uuid": "live", "is_trashed": False}),
    ]
    automation.stage_lead.return_value.update(skipped=3)
    records = [SimpleNamespace(file_id=uid, note_id=42, size=3) for uid in ("gone", "trashed", "live")]
    monkeypatch.setattr(approvals, "verified_records", AsyncMock(return_value=records))
    automation.delete_verified_original = AsyncMock(return_value=True)
    asyncio.run(sync.main())
    automation.delete_verified_original.assert_awaited_once_with(records[-1])


def test_incomplete_inventory_does_not_authorize_deletion(poll, monkeypatch):
    from src.services.core.crm import drive_delete_approvals as approvals

    amo, automation = poll
    monkeypatch.setattr(sys, "argv", ["sync", "--recent", "100", "--stage-existing", "--auto-delete-verified"])
    amo._request_with_auth.side_effect = [
        page([{"id": 4, "entity_id": 1, "note_type": "attachment"}]),
        Mock(status_code=200, json=lambda: {"drive_url": "https://drive.example.amocrm.ru"}),
        files({"uuid": "live", "is_trashed": False}, more=True),
        Mock(status_code=503),
    ]
    automation.stage_lead.return_value.update(skipped=1)
    record = SimpleNamespace(file_id="live", note_id=42, size=3)
    monkeypatch.setattr(approvals, "verified_records", AsyncMock(return_value=[record]))
    automation.delete_verified_original = AsyncMock(return_value=True)
    with pytest.raises(SystemExit):
        asyncio.run(sync.main())
    automation.delete_verified_original.assert_not_awaited()
