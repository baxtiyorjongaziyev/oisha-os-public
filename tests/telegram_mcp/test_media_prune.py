"""Synthetic local files only. No Telegram session, Drive access or host marker."""
import os
import time
from unittest.mock import Mock

import pytest

from src.services.core.telegram_mcp.attachments import sources


@pytest.fixture
def media(tmp_path, monkeypatch):
    marker = tmp_path / "oisha-media-drive-managed"
    monkeypatch.setattr(sources, "DRIVE_MANAGED_MARKER", marker)
    monkeypatch.setenv("TELEGRAM_MCP_MEDIA_DIR", str(tmp_path / "media"))
    root = sources.media_root()
    old = root / "downloads" / "old.txt"
    fresh = root / "uploads" / "fresh.txt"
    for path in (old, fresh):
        path.parent.mkdir()
        path.write_bytes(b"synthetic")
    stamp = time.time() - sources.KEEP_SECONDS - 60
    os.utime(old, (stamp, stamp))
    return marker, old, fresh


def test_unmanaged_host_keeps_default_expiry(media):
    _, old, fresh = media
    sources.prune()
    assert not old.exists() and fresh.read_bytes() == b"synthetic"


def test_managed_host_preserves_originals_until_verified(media):
    marker, old, fresh = media
    marker.touch()
    sources.prune()
    assert old.read_bytes() == fresh.read_bytes() == b"synthetic"


@pytest.mark.parametrize("error", [PermissionError(), OSError("device unavailable")])
def test_marker_lookup_errors_preserve_originals(media, monkeypatch, error):
    _, old, _ = media
    marker = Mock()
    marker.lstat.side_effect = error
    monkeypatch.setattr(sources, "DRIVE_MANAGED_MARKER", marker)
    sources.prune()
    assert old.exists()


def test_host_switch_during_scan_protects_originals(media, monkeypatch):
    _, old, _ = media
    marker = Mock()
    marker.lstat.side_effect = [FileNotFoundError(), object()]
    monkeypatch.setattr(sources, "DRIVE_MANAGED_MARKER", marker)
    sources.prune()
    assert old.exists()
