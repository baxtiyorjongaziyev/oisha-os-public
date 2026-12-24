"""download_media: faqat oʻqish, tasdiqsiz; sarlavha oʻchirish/bloklash demaydi."""
from datetime import datetime, timedelta, timezone

from src.services.core.telegram_mcp.approval_ui import build_approval_card
from src.services.core.telegram_mcp.models import PendingOperation
from src.services.core.telegram_mcp.policy import classify_call, classify_tool

UPSTREAM = {"destructiveHint": True, "openWorldHint": True}


def test_download_without_path_runs_without_approval():
    decision = classify_call(
        "download_media", UPSTREAM, {"chat_id": 7100000006, "message_id": 2207914},
        auto=frozenset(), team=frozenset(),
    )
    assert decision.automatic and decision.risk == "read" and not decision.notify_owner


def test_download_with_custom_path_still_asks():
    for path in ("/home/deploy/oisha-os/.env", "x.jpg"):
        decision = classify_call(
            "download_media", UPSTREAM, {"chat_id": 1, "message_id": 2, "file_path": path},
            auto=frozenset(), team=frozenset(),
        )
        assert not decision.automatic


def test_classify_tool_alone_keeps_download_gated():
    # Tasdiqlash tugmasi bosilganda executor shu yoʻlni tekshiradi.
    assert not classify_tool("download_media", None, frozenset()).automatic


def test_removals_still_ask():
    for name in ("delete_message", "block_user", "ban_user", "leave_chat"):
        assert not classify_call(name, UPSTREAM, {"chat_id": 1}, auto=frozenset(), team=frozenset()).automatic


def _op(tool, risk):
    now = datetime.now(timezone.utc)
    return PendingOperation(
        id="op1", tool_name=tool, arguments={"chat_id": 1, "message_id": 2},
        payload_hash="h", requester="claude-ai", risk=risk, status="pending",
        created_at=now, expires_at=now + timedelta(minutes=15),
    )


def test_card_titles_match_real_action():
    download = build_approval_card(_op("download_media", "destructive"))[0]
    assert "O‘CHIRISH/BLOKLASH" not in download and "YUKLAB OLISH" in download
    assert "O‘CHIRISH/BLOKLASH" in build_approval_card(_op("delete_messages", "destructive"))[0]
    assert "O‘CHIRISH/BLOKLASH" in build_approval_card(_op("block_user", "destructive"))[0]
    assert "XABAR YUBORISH" in build_approval_card(_op("send_file", "destructive"))[0]
    assert "HISOB SOZLAMASI" in build_approval_card(_op("set_privacy_settings", "destructive"))[0]
