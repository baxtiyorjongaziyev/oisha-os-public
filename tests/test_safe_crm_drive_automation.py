"""Unit tests for safe CRM Drive orchestration (no external network)."""
import asyncio
from unittest.mock import Mock, AsyncMock
import pytest

from src.services.core.crm.safe_drive_automation import (
    SafeCRMDriveAutomation, CopyRecord,
)


def _service():
    amo = Mock()
    amo.base_url = "https://example.amocrm.ru"
    amo.get_lead_notes = AsyncMock(return_value=[])
    amo.last_error = None
    amo.add_lead_note.return_value = {"ok": True}
    drive = Mock()
    drive.service.files.return_value.list.return_value.execute.return_value = {"files": []}
    drive.create_folder.return_value = "folder-123"
    return SafeCRMDriveAutomation(amo, drive, "root-123"), amo, drive


def test_missing_root_is_rejected():
    with pytest.raises(ValueError):
        SafeCRMDriveAutomation(Mock(), Mock(), "")


def test_folder_created_and_crm_link_written():
    automation, amo, drive = _service()
    folder = asyncio.run(automation.ensure_lead_folder(42))
    assert folder == "folder-123"
    drive.create_folder.assert_called_once_with("amoCRM_Lead_42", "root-123")
    note = amo.add_lead_note.call_args.args[1]
    assert "https://drive.google.com/drive/folders/folder-123" in note
    assert "https://example.amocrm.ru/leads/detail/42" in note


def test_existing_folder_and_link_are_reused():
    automation, amo, drive = _service()
    drive.service.files.return_value.list.return_value.execute.return_value = {
        "files": [{"id": "folder-123"}]
    }
    amo.get_lead_notes.return_value = [
        {"params": {"text": "[OISHA_DRIVE_FOLDER] folder-123"}}
    ]
    assert asyncio.run(automation.ensure_lead_folder(42)) == "folder-123"
    drive.create_folder.assert_not_called()
    amo.add_lead_note.assert_not_called()


def test_deletion_requires_explicit_approval():
    automation, amo, _ = _service()
    record = CopyRecord(42, 7, "uuid", "drive-id", "https://example", "hash", 2)
    with pytest.raises(PermissionError):
        asyncio.run(automation.delete_approved_original(
            record, approval_id="not-approved", acting_owner_id=0
        ))
    amo.delete_note.assert_not_called()


def test_staging_ignores_non_file_notes():
    automation, amo, _ = _service()
    assert asyncio.run(automation.stage_file(42, {
        "id": 8, "note_type": "common",
    })) is None
    amo.download_file.assert_not_called()


def test_deal_without_files_gets_no_folder_or_note():
    automation, amo, drive = _service()
    amo.get_lead_notes.return_value = [{"id": 8, "note_type": "common", "params": {}}]
    assert asyncio.run(automation.stage_lead(42)) == {"copied": 0, "skipped": 0, "missing": 0, "errors": 0}
    drive.create_folder.assert_not_called()
    amo.add_lead_note.assert_not_called()


def test_attachment_note_is_staged(monkeypatch):
    import hashlib
    from src.services.core.crm.drive_delete_approvals import verified_records

    # The real class keeps the temp file open, which blocks its removal on Windows.
    monkeypatch.setattr("googleapiclient.http.MediaFileUpload", Mock())
    automation, amo, drive = _service()
    note = {"id": 9, "note_type": "attachment", "params": {"file_uuid": "u", "file_name": "a.pdf"}}
    amo.get_lead_notes.return_value = [note]
    amo.download_file.return_value = b"data"
    drive.service.files.return_value.create.return_value.execute.return_value = {
        "id": "drive-9", "size": "4",
        "md5Checksum": hashlib.md5(b"data", usedforsecurity=False).hexdigest(),
    }
    assert asyncio.run(automation.stage_lead(42))["copied"] == 1

    receipt = amo.add_lead_note.call_args.args[1]
    amo.get_lead_notes.return_value = [note, {"id": 10, "note_type": "common", "params": {"text": receipt}}]
    assert [r.drive_id for r in asyncio.run(verified_records(amo, 42))] == ["drive-9"]
    assert asyncio.run(automation.stage_lead(42))["skipped"] == 1


def test_sync_script_runs_directly_like_systemd(tmp_path):
    import os
    import subprocess
    import sys
    from pathlib import Path

    script = Path(__file__).resolve().parents[1] / "scripts" / "safe_crm_drive_sync.py"
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    done = subprocess.run(
        [sys.executable, str(script), "--help"],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120,
    )
    assert done.returncode == 0, done.stderr[-500:]


def _response(status, payload=None, content=b""):
    response = Mock(status_code=status, content=content)
    response.json.return_value = payload or {}
    return response


def _downloader():
    from src.services.core.crm.amocrm.files_reports import AmoCRMFilesReportsMixin

    amo = AmoCRMFilesReportsMixin()
    amo.base_url = "https://example.amocrm.ru"
    amo._load_token = lambda: None
    amo._get_headers = dict
    return amo


def test_download_uses_account_drive_url(monkeypatch):
    from src.services.core.crm.amocrm import files_reports

    get = Mock(side_effect=[
        _response(200, {"drive_url": "https://drive-b.amocrm.ru"}),
        _response(200, {"_links": {"download": {"href": "https://drive-b.amocrm.ru/dl"}}}),
        _response(200, content=b"data"),
    ])
    monkeypatch.setattr(files_reports.requests, "get", get)
    assert _downloader().download_file("u-1") == b"data"
    assert get.call_args_list[0].kwargs["params"] == {"with": "drive_url"}
    assert get.call_args_list[1].args[0] == "https://drive-b.amocrm.ru/v1.0/files/u-1"


@pytest.mark.parametrize("url", [
    "https://evil.example", "http://drive-b.amocrm.ru", "https://amocrm.ru.evil.example",
])
def test_token_is_never_sent_to_untrusted_host(monkeypatch, url):
    from src.services.core.crm.amocrm import files_reports

    meta = _response(200, {"_links": {"download": {"href": url}}})
    good = _response(200, {"drive_url": "https://drive-b.amocrm.ru"})
    for responses in ([_response(200, {"drive_url": url})], [good, meta]):
        get = Mock(side_effect=responses)
        monkeypatch.setattr(files_reports.requests, "get", get)
        assert _downloader().download_file("u-1") is None
        assert get.call_count == len(responses)


def test_file_deleted_between_metadata_and_download(monkeypatch):
    from src.services.core.crm.amocrm import files_reports

    monkeypatch.setattr(files_reports.requests, "get", Mock(side_effect=[
        _response(200, {"drive_url": "https://drive-b.amocrm.ru"}),
        _response(200, {"_links": {"download": {"href": "https://drive-b.amocrm.ru/dl"}}}),
        _response(404),
    ]))
    with pytest.raises(FileNotFoundError):
        _downloader().download_file("u-1")


def test_file_deleted_in_crm_is_skipped_not_an_error(monkeypatch):
    from src.services.core.crm.amocrm import files_reports

    monkeypatch.setattr(files_reports.requests, "get", Mock(side_effect=[
        _response(200, {"drive_url": "https://drive-b.amocrm.ru"}), _response(404),
    ]))
    automation, amo, drive = _service()
    amo.get_lead_notes.return_value = [
        {"id": 9, "note_type": "attachment", "params": {"file_uuid": "u-1"}}
    ]
    amo.download_file = _downloader().download_file
    assert asyncio.run(automation.stage_lead(42)) == {"copied": 0, "skipped": 0, "missing": 1, "errors": 0}
    drive.create_folder.assert_not_called()


def test_auto_delete_refuses_without_copy_receipt():
    automation, amo, _ = _service()
    record = CopyRecord(42, 7, "uuid", "drive-id", "https://example", "hash", 2)
    with pytest.raises(PermissionError, match="receipt"):
        asyncio.run(automation.delete_verified_original(record))
    amo.delete_note.assert_not_called()


def test_auto_delete_refuses_on_drive_hash_mismatch(monkeypatch):
    automation, amo, drive = _service()
    record = CopyRecord(42, 7, "uuid", "drive-id", "https://example", "0" * 64, 2)
    amo.get_lead_notes.return_value = [{"params": {
        "text": "[OISHA_DRIVE_COPY] lead=42 note=7 drive=drive-id"}}]
    drive.service.files.return_value.get.return_value.execute.return_value = {"size": "2"}

    class Downloader:
        def __init__(self, buf, _request):
            buf.write(b"xy")

        def next_chunk(self):
            return None, True
    monkeypatch.setattr("googleapiclient.http.MediaIoBaseDownload", Downloader)
    with pytest.raises(RuntimeError, match="hash mismatch"):
        asyncio.run(automation.delete_verified_original(record))
    amo.delete_note.assert_not_called()
