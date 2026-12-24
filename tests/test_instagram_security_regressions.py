"""Regression proof for Instagram webhook security and CRM compatibility."""

import hashlib
import hmac
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from src.api_server import app
from src.services.core.instagram.lead_qualifier import sync_lead_to_amocrm
from src.services.core.instagram_agent import process_instagram_webhook


client = TestClient(app)


def test_webhook_signature_uses_exact_raw_body():
    raw_body = b'{"object": "instagram", "entry": []}'
    secret = "test-secret"
    signature = "sha256=" + hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()

    with patch("src.services.core.instagram_agent.settings.META_APP_SECRET", SecretStr(secret)):
        response = client.post(
            "/api/instagram/webhook",
            content=raw_body,
            headers={"content-type": "application/json", "x-hub-signature-256": signature},
        )

    assert response.status_code == 200


def test_webhook_rejects_unsigned_request_without_app_secret():
    with patch("src.services.core.instagram_agent.settings.META_APP_SECRET", None):
        response = client.post("/api/instagram/webhook", json={"object": "instagram"})

    assert response.status_code == 403


@pytest.mark.asyncio
@patch("src.services.core.instagram_agent.reply_to_comment", return_value=True)
@patch("src.services.core.instagram_agent.like_comment", return_value=True)
@patch("src.services.core.instagram_agent.generate_comment_reply", new_callable=AsyncMock)
@patch("src.services.core.instagram_agent.notify_crm")
async def test_mention_event_is_processed(mock_notify, mock_reply, _mock_like, _mock_reply_api):
    mock_reply.return_value = "Rahmat!"
    payload = {
        "object": "instagram",
        "entry": [{
            "id": "page-id",
            "changes": [{
                "field": "mentions",
                "value": {
                    "id": "mention-id",
                    "text": "@oisha branding kerak",
                    "verb": "add",
                    "from": {"id": "user-id", "username": "client"},
                },
            }],
        }],
    }

    await process_instagram_webhook(payload, AsyncMock())

    assert mock_notify.call_args.args[0] == "Instagram Mention"


@pytest.mark.asyncio
async def test_crm_sync_goes_through_hunter(monkeypatch):
    """IG lid faqat Hunter orqali yoziladi: telefon + ig:<id> kaliti, Sotuv voronkasi."""
    from src.services.core.instagram import leadgen_router
    from src.services.core.leads import hunter

    submit = AsyncMock(return_value=hunter.WriteResult(True, hunter.SENT, 22))
    monkeypatch.setattr(hunter.HunterWriter, "submit", submit)
    monkeypatch.setattr(leadgen_router, "_amocrm_instance", MagicMock)

    assert await sync_lead_to_amocrm("Ali", "+998901234567", details="Branding", ig_user_id="1789") == 22
    cand = submit.await_args.args[0]
    assert (cand.source, cand.kind, cand.phone, cand.external_id) == (
        "instagram", hunter.INBOUND, "+998901234567", "ig:1789")
    assert "Branding" in cand.note


@pytest.mark.asyncio
async def test_crm_sync_returns_none_when_hunter_defers(monkeypatch):
    from src.services.core.instagram import leadgen_router
    from src.services.core.leads import hunter

    monkeypatch.setattr(hunter.HunterWriter, "submit",
                        AsyncMock(return_value=hunter.WriteResult(False, hunter.PENDING, error="x")))
    monkeypatch.setattr(leadgen_router, "_amocrm_instance", MagicMock)
    assert await sync_lead_to_amocrm("Ali", "+998901234567") is None
    assert await sync_lead_to_amocrm("Ali", "") is None
