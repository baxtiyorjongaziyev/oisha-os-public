from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from src.services.core.academy_delivery.policy import Journal, allowed, nonce

START = datetime(2026, 12, 27, tzinfo=ZoneInfo("Asia/Tashkent"))


def test_disjoint_slots_and_no_next_day_mixing():
    def due(day, time, part, takeover=False):
        clock = START + timedelta(days=day - 1, minutes=time)
        return allowed(clock, day, part, takeover=takeover)

    assert not due(4, 543, "video")
    assert due(4, 550, "video")
    assert due(4, 555, "pdf")
    assert not due(8, 595, "pdf")
    assert not due(8, 614, "quiz", True)
    assert not due(8, 640, "quiz")
    assert due(8, 640, "quiz", True)
    assert due(8, 640, "pdf", True)
    assert not due(8, 1441, "quiz")
    assert due(8, 1444, "quiz")
    assert not due(8, 1980, "quiz")
    assert not due(65, 610, "video")


@pytest.mark.parametrize("day,part", [(4, "pdf"), (4, "quiz"), (8, "pdf"), (64, "quiz")])
def test_handoff_window_covers_midnight_until_next_lesson(day, part):
    origin = START + timedelta(days=day - 1)
    cutoff = origin.replace(hour=10, minute=25)
    assert not allowed(cutoff - timedelta(seconds=1), day, part, takeover=True)
    assert allowed(cutoff, day, part) is (day <= 7 and part == "pdf")
    assert allowed(cutoff, day, part, takeover=True)
    midnight = origin + timedelta(days=1)
    assert allowed(midnight, day, part, takeover=True)
    assert allowed(midnight.replace(hour=8, minute=59), day, part, takeover=True)
    assert not allowed(midnight.replace(hour=9), day, part, takeover=True)


def test_single_claim_across_connections_and_restarts(tmp_path):
    db = tmp_path / "receipts.sqlite"
    now = START
    with Journal(db) as a, Journal(db) as b:
        assert a.claim(4, "quiz", now)
        assert not b.claim(4, "quiz", now)
        assert not b.claim(4, "quiz", now + timedelta(seconds=40))
        assert b.claim(4, "video", now)
    with Journal(db) as b:
        assert not b.claim(4, "quiz", now + timedelta(seconds=45))
        b.confirm(4, "quiz", 150)
        assert not b.claim(4, "quiz", now + timedelta(hours=4))
        assert b.receipt(4, "quiz") == 150
        assert b.receipt(4, "video") is None
        assert nonce(-3, 4, "pdf") != nonce(-3, 4, "quiz")
        # A retry after deployment must preserve the previous Telegram random_id.
        assert nonce(-3, 4, "pdf") == 8180103154615363364
        assert 0 < nonce(-3, 4, "pdf") < 2**63
        with pytest.raises(ValueError):
            b.confirm(4, "pdf", 0)


def test_drive_refuses_shared_or_changed_media_before_upload():
    import hashlib
    from unittest.mock import MagicMock

    from src.services.core.academy_delivery.materials import Drive

    files = MagicMock()
    raw = b"%PDF-1.5\nSample content"
    files.get.return_value.execute.return_value = {
        "name": "PS-04.pdf", "shared": False, "trashed": False, "parents": ["private"],
        "size": str(len(raw)), "mimeType": "application/pdf",
    }
    files.get_media.return_value.execute.return_value = raw
    row = {"day": 4, "pdf_id": "sample", "pdf_bytes": len(raw), "pdf_sha256": hashlib.sha256(raw).hexdigest()}
    source = Drive({"folder_id": "private"}, files)
    assert source.pdf(row) == raw
    files.get.return_value.execute.return_value["shared"] = True
    with pytest.raises(ValueError):
        source.pdf(row)
    files.get.return_value.execute.return_value["shared"] = False
    files.get_media.return_value.execute.return_value = raw[::-1]
    with pytest.raises(ValueError):
        source.pdf(row)
