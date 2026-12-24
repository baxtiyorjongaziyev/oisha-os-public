"""Meta nima yuborgani jurnalda koʻrinsin, lekin matn, ism va identifikator chiqmasin."""
import pytest

from src.services.core.instagram import webhook_processor
from src.services.core.instagram.webhook_events import event_kinds

SECRET_TEXT = "Logo narxi qancha 901234567"


def _event(**extra):
    return {"sender": {"id": "1234567890"}, "recipient": {"id": "111"}, **extra}


def test_kinds_tell_who_controls_the_chat_and_never_show_content():
    payload = {"object": "instagram", "entry": [{
        "id": "111",
        "messaging": [_event(message={"mid": "m1", "text": SECRET_TEXT}),
                      _event(message={"mid": "m2", "text": SECRET_TEXT, "is_echo": True}),
                      _event(read={"mid": "m1"})],
        "standby": [_event(message={"mid": "m3", "text": SECRET_TEXT})],
        "changes": [{"field": "comments", "value": {"text": SECRET_TEXT}}]}]}
    kinds = event_kinds(payload)
    assert kinds == ("instagram.changes.comments=1 instagram.messaging.echo=1 instagram.messaging.message=1 "
                     "instagram.messaging.read=1 instagram.standby.message=1")
    assert SECRET_TEXT not in kinds and "1234567890" not in kinds


@pytest.mark.parametrize("payload,expected", [
    ({"object": "page", "entry": [{"changes": [{"field": "leadgen"}, {"field": "leadgen"}]}]},
     "page.changes.leadgen=2"),
    ({"object": "instagram", "entry": []}, "instagram.empty=1"),
    ({"object": "x\ninjected=1", "entry": [{"changes": [{"field": "+998901234567"}]}]}, "unknown.changes.unknown=1"),
    ({"object": "instagram", "entry": ["bad", {"messaging": ["bad"], "standby": "bad", "changes": {"a": 1}}]},
     "instagram.empty=1"),
    ({"object": "instagram", "entry": [{"messaging": [_event(message=None), _event(new_thing={})]}]},
     "instagram.messaging.message=1 instagram.messaging.other=1"),
])
def test_unexpected_shapes_never_raise(payload, expected):
    assert event_kinds(payload) == expected


@pytest.mark.asyncio
async def test_every_delivery_leaves_one_line(monkeypatch):
    seen = []
    monkeypatch.setattr(webhook_processor.logger, "info", lambda event, **kw: seen.append((event, kw)))
    monkeypatch.setattr(webhook_processor, "_get_meta_credentials", lambda: ("", "111"))
    await webhook_processor.process_instagram_webhook(
        {"object": "instagram", "entry": [{"id": "111", "standby": [_event(message={"text": SECRET_TEXT})]}]}, db=object())
    assert seen == [("[META] webhook kinds", {"kinds": "instagram.standby.message=1"})]
