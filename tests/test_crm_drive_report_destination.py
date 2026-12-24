"""The CRM / Drive technical report belongs to the business assistant group."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts import safe_crm_drive_sync as sync

SALES_GROUP_ID = -1009000001001


@pytest.mark.parametrize(("override", "expected"), [
    (None, -1009000001002), ("", -1009000001002), ("-100777", -100777),
])
def test_report_goes_to_business_assistant_group(monkeypatch, override, expected):
    if override is None:
        monkeypatch.delenv("BUSINESS_ASSISTANT_GROUP_ID", raising=False)
    else:
        monkeypatch.setenv("BUSINESS_ASSISTANT_GROUP_ID", override)
    monkeypatch.setattr(sync, "settings", SimpleNamespace(
        BOT_TOKEN=SimpleNamespace(get_secret_value=lambda: "test-token"),
        CRM_GROUP_ID=SALES_GROUP_ID,
    ))
    post = Mock()
    monkeypatch.setattr(sync.requests, "post", post)

    assert sync.report_telegram("hisobot") is True
    assert post.call_count == 1
    assert post.call_args.kwargs["json"] == {"chat_id": expected, "text": "hisobot"}
