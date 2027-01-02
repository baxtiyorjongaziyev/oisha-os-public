"""Synthetic messages only. No network or production policy file."""
import json
import time
from unittest.mock import AsyncMock

import pytest

from src.services.core.instagram import crm_inbox, direct_events, webhook_processor


@pytest.fixture
def policy(tmp_path, monkeypatch):
    path = tmp_path / "private.json"
    monkeypatch.setenv("CRM_PRIVACY_EXCLUSIONS_PATH", str(path))
    monkeypatch.setenv("OISHA_CHAT_DB_PATH", str(tmp_path / "chat.db"))
    monkeypatch.setenv("INSTAGRAM_CRM_REPLY", "on")
    monkeypatch.setenv("INSTAGRAM_DIRECT_UNSORTED", "1")
    return path


def _row(chat, number):
    return {
        "id": "synthetic-" + chat, "chat_id": chat, "contact_id": "41", "origin": "instagram",
        "entity_type": "leads", "entity_id": "51", "text": number, "created_at": str(int(time.time())),
        "author": {"type": "external", "name": "Example"},
    }


@pytest.mark.parametrize("rule", [
    {"chat_ids": ["restricted"]}, {"chat_names": ["example"]}, {"contact_ids": [41]},
    {"lead_ids": [51]}, None,
])
def test_both_crm_paths_filter_before_storage(policy, rule):
    if rule is not None:
        policy.write_text(json.dumps(rule), encoding="utf-8")
    data = {"message": {"add": [_row("restricted", "+1 202 555 0141\n+1 202 555 0132")]}}
    direct_events.record_crm(data)
    crm_inbox.record(data)
    assert not direct_events.pending()
    with crm_inbox._db() as db:
        assert db.execute("SELECT count(*) FROM ig_crm_messages").fetchone()[0] == 0


@pytest.mark.parametrize("request_text", [
    "Yozmang +1 202 555 0141\n+1 202 555 0132", "Narx https://wa.me/12025550132", "Logo +1 202 555 0132",
])
def test_hidden_phone_keeps_request_without_digits(policy, request_text):
    policy.write_text(json.dumps({"phones": ["12025550132"]}), encoding="utf-8")
    data = {"message": {"add": [_row("sales", request_text)]}}
    direct_events.record_crm(data)
    crm_inbox.record(data)
    receipts = direct_events.pending()
    if request_text.startswith("Yozmang"):
        event, = receipts
        assert not event.number and not event.extra
    else:
        assert not receipts
    with crm_inbox._db() as db:
        text, = db.execute("SELECT text FROM ig_crm_messages").fetchone()
    assert text.startswith(request_text.split()[0])
    assert not any(c.isdigit() for c in text)


def test_mixed_batch_keeps_allowed_multiple_numbers(policy):
    policy.write_text(json.dumps({"chat_ids": ["restricted"]}), encoding="utf-8")
    sales = _row("sales", "+1 202 555 0141\n+1 202 555 0132")
    data = {"message": {"add": [_row("restricted", "+1 202 555 0142"), sales]}}
    direct_events.record_crm(data)
    crm_inbox.record(data)
    receipt, = direct_events.pending()
    assert (receipt.key, receipt.number, receipt.extra) == ("direct:chat:41:sales", "+12025550141", ("+12025550132",))
    with crm_inbox._db() as db:
        assert [r[0] for r in db.execute("SELECT chat FROM ig_crm_messages")] == ["sales"]


@pytest.mark.asyncio
@pytest.mark.parametrize("rule", [{"user_ids": [47]}, {"phones": ["12025550132"]}, None])
async def test_direct_skips_before_media_ad_or_storage(policy, rule, monkeypatch):
    if rule is not None:
        policy.write_text(json.dumps(rule), encoding="utf-8")
    for obj, name in [(webhook_processor.dm_media, "enrich"), (webhook_processor, "_mark_ad_sender"),
                      (webhook_processor.dm_unsend, "remember"), (webhook_processor, "_process_dm")]:
        monkeypatch.setattr(obj, name, AsyncMock(side_effect=AssertionError(name)))
    await webhook_processor._handle_dm_event("47", "+1 202 555 0132", "42", None, ad_id="demo")


def test_opt_out_with_private_number_invalidates_older_evidence(policy):
    policy.write_text(json.dumps({"phones": ["12025550132"]}), encoding="utf-8")
    for message in ("+1 202 555 0141", "Do not call +1 202 555 0132"):
        direct_events.record_crm({"message": {"add": [_row("sales", message)]}})
        direct_events.record_meta("47", message)
    receipts = direct_events.pending()
    assert len(receipts) == 2
    assert all(not event.number and not event.extra for event in receipts)


@pytest.mark.parametrize("channel", ["instagram", "crm"])
@pytest.mark.parametrize("delta", [-1, 0, 1])
def test_protected_opt_out_arrives_before_phone(policy, channel, delta):
    policy.write_text(json.dumps({"phones": ["12025550132"]}), encoding="utf-8")
    at = int(time.time()) - 30

    def receive(text, when):
        if channel == "instagram":
            direct_events.record_meta("47", text, when)
        else:
            row = dict(_row("sales", text), created_at=str(when))
            direct_events.record_crm({"message": {"add": [row]}})

    stop = "Do not call +1 202 555 0132"
    receive(stop, at)
    event, = direct_events.pending()
    assert (event.number, event.extra, event.received) == ("", (), at)
    receive("+1 202 555 0141", at + delta)
    event, = direct_events.pending()
    expected = ("+12025550141", (), at + delta) if delta > 0 else ("", (), at)
    assert (event.number, event.extra, event.received) == expected
    receive(stop, at)
    assert direct_events.pending() == [event]


@pytest.mark.asyncio
async def test_protected_number_from_audio_skips_storage(policy, monkeypatch):
    policy.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(direct_events, "is_excluded_phone", lambda n: n == "+12025550132")
    monkeypatch.setattr(webhook_processor, "_is_ad_sender", AsyncMock(return_value=True))
    enrich = AsyncMock(return_value="Narx +1 202 555 0132")
    monkeypatch.setattr(webhook_processor.dm_media, "enrich", enrich)
    monkeypatch.setattr(webhook_processor.dm_unsend, "remember", AsyncMock(side_effect=AssertionError))
    await webhook_processor._handle_dm_event("47", "", "42", None, media=[("audio", "synthetic")])
    enrich.assert_awaited_once()
