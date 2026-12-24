import hashlib
import hmac

import pytest

from src.services.core.crm.wa_amo_bridge import bridge, cloud_api


class FakeStore:
    def __init__(self):
        self.rows = {}

    async def has_amo_msg(self, key):
        return key in self.rows

    async def record(self, amo_msg_id, tg_msg_id, account_key, tg_user_id, direction, status="sent"):
        self.rows[amo_msg_id] = (account_key, tg_user_id, direction)


class FakeAmoJo:
    scope_id = "scope"

    def __init__(self):
        self.events, self.statuses = [], []

    def build_message_event(self, **kw):
        return kw

    async def send_event(self, event):
        self.events.append(event)
        return {}

    async def send_status(self, msg_id, status, error=""):
        self.statuses.append((msg_id, status, error))
        return True


@pytest.fixture(autouse=True)
def _phone_id(monkeypatch):
    monkeypatch.setenv("WHATSAPP_PHONE_NUMBER_ID", "111")


def _webhook(text="salom", wamid="wamid.1", wa_from="447911123456"):
    return {
        "object": "whatsapp_business_account",
        "entry": [{"changes": [{"value": {
            "metadata": {"phone_number_id": "111"},
            "contacts": [{"wa_id": wa_from, "profile": {"name": "John"}}],
            "messages": [{"from": wa_from, "id": wamid, "type": "text", "text": {"body": text}}],
        }}]}],
    }


def test_signature(monkeypatch):
    monkeypatch.setenv("META_APP_SECRET", "s3")
    body = b'{"a":1}'
    sig = "sha256=" + hmac.new(b"s3", body, hashlib.sha256).hexdigest()
    assert cloud_api.verify_signature(body, sig)
    assert not cloud_api.verify_signature(body, "sha256=bad")
    assert not cloud_api.verify_signature(body, "")


def test_signature_fails_closed_without_secret(monkeypatch):
    monkeypatch.setenv("META_APP_SECRET", "")
    monkeypatch.setattr("src.settings.settings.META_APP_SECRET", None, raising=False)
    assert not cloud_api.verify_signature(b"x", "sha256=abc")


def test_conversation_ids():
    assert cloud_api.conversation_id("447911123456") == "wa:447911123456"
    assert cloud_api.wa_id_from_conversation("wa:447911123456") == "447911123456"
    assert cloud_api.wa_id_from_conversation("123456789") is None
    assert cloud_api.wa_id_from_conversation("wa:12ab") is None


def test_payloads():
    assert cloud_api.build_payload("1", "hi")["text"]["body"] == "hi"
    p = cloud_api.build_payload("1", "cap", {"type": "file", "url": "https://x/f.pdf", "name": "f.pdf"})
    assert p["type"] == "document" and p["document"]["filename"] == "f.pdf"
    assert cloud_api.build_payload("1", "c", {"type": "picture", "url": "https://x/a.jpg"})["type"] == "image"


@pytest.mark.asyncio
async def test_inbound_forwards_and_dedupes(monkeypatch):
    monkeypatch.setattr(bridge, "is_private_contact", lambda **kw: False)
    amojo, store = FakeAmoJo(), FakeStore()
    assert await bridge.handle_webhook(_webhook(), amojo, store) == (1, 0)
    ev = amojo.events[0]
    assert ev["conversation_id"] == "wa:447911123456"
    assert ev["phone"] == "+447911123456" and ev["sender_name"] == "John" and ev["text"] == "salom"
    assert await bridge.handle_webhook(_webhook(), amojo, store) == (0, 0)  # Meta retry
    assert len(amojo.events) == 1


@pytest.mark.asyncio
async def test_inbound_skips_statuses_and_other_objects(monkeypatch):
    monkeypatch.setattr(bridge, "is_private_contact", lambda **kw: False)
    amojo = FakeAmoJo()
    statuses = {"object": "whatsapp_business_account", "entry": [{"changes": [{"value": {"statuses": [{}]}}]}]}
    assert await bridge.handle_webhook(statuses, amojo, FakeStore()) == (0, 0)
    assert await bridge.handle_webhook({"object": "page"}, amojo, FakeStore()) == (0, 0)
    assert amojo.events == []


@pytest.mark.asyncio
async def test_inbound_media_placeholder(monkeypatch):
    monkeypatch.setattr(bridge, "is_private_contact", lambda **kw: False)
    body = _webhook()
    body["entry"][0]["changes"][0]["value"]["messages"][0] = {
        "from": "447911123456", "id": "w2", "type": "image", "image": {"caption": "logo"},
    }
    amojo = FakeAmoJo()
    await bridge.handle_webhook(body, amojo, FakeStore())
    assert amojo.events[0]["text"] == "[rasm] logo"


@pytest.mark.asyncio
async def test_dispatch_success_and_error(monkeypatch):
    monkeypatch.setenv("WA_AMO_BRIDGE_ENABLED", "1")
    monkeypatch.setattr(bridge, "is_private_contact", lambda **kw: False)
    amojo, store = FakeAmoJo(), FakeStore()

    async def ok(to, text, media=None):
        return "wamid.x", ""

    monkeypatch.setattr(cloud_api, "send", ok)
    status, _ = await bridge.dispatch(amo_msg_id="m1", text="hi", media=None, wa_id="447911123456",
                                      amojo=amojo, store=store)
    assert status == 200 and amojo.statuses[-1][1] == 1

    async def fail(to, text, media=None):
        return None, "24h"

    monkeypatch.setattr(cloud_api, "send", fail)
    status, _ = await bridge.dispatch(amo_msg_id="m2", text="hi", media=None, wa_id="447911123456",
                                      amojo=amojo, store=store)
    assert status == 502 and amojo.statuses[-1][1] == -1


@pytest.mark.asyncio
async def test_outbound_routes_wa_client(monkeypatch):
    from src.services.core.crm.tg_amo_bridge import outbound

    seen = {}

    async def fake_dispatch(**kw):
        seen.update(kw)
        return 200, {"status": "ok"}

    monkeypatch.setattr(bridge, "dispatch", fake_dispatch)
    data = {"message": {"msg_id": "m9", "text": "hello", "conversation": {"client_id": "wa:447911123456"}}}
    status, _ = await outbound.dispatch(data, FakeAmoJo(), FakeStore())
    assert status == 200 and seen["wa_id"] == "447911123456" and seen["text"] == "hello"


def test_audio_and_long_caption_split():
    assert cloud_api.build_payload("1", "x", {"type": "audio", "url": "u"})["type"] == "audio"
    long = "a" * 1100
    assert "caption" not in cloud_api.build_payload("1", long, {"type": "picture", "url": "u"})["image"]
    assert cloud_api.text_needs_separate_message(long, {"type": "picture"})
    assert cloud_api.text_needs_separate_message("hi", {"type": "voice"})
    assert not cloud_api.text_needs_separate_message("hi", {"type": "picture"})


@pytest.mark.asyncio
async def test_inbound_filters_other_phone_number_and_reports_failure(monkeypatch):
    monkeypatch.setattr(bridge, "is_private_contact", lambda **kw: False)
    monkeypatch.setenv("WHATSAPP_PHONE_NUMBER_ID", "111")
    body = _webhook()
    body["entry"][0]["changes"][0]["value"]["metadata"] = {"phone_number_id": "222"}
    amojo = FakeAmoJo()
    assert await bridge.handle_webhook(body, amojo, FakeStore()) == (0, 0)
    body["entry"][0]["changes"][0]["value"]["metadata"] = {"phone_number_id": "111"}

    async def rejected(event):
        return None

    amojo.send_event = rejected
    store = FakeStore()
    assert await bridge.handle_webhook(body, amojo, store) == (0, 1)
    assert store.rows == {}


@pytest.mark.asyncio
async def test_dispatch_private_contact_and_split(monkeypatch):
    monkeypatch.setenv("WA_AMO_BRIDGE_ENABLED", "1")
    amojo, store, calls = FakeAmoJo(), FakeStore(), []

    async def ok(to, text, media=None):
        calls.append(media)
        texts.append(text)
        return "wamid.x", ""

    texts = []
    monkeypatch.setattr(cloud_api, "send", ok)
    monkeypatch.setattr(bridge, "is_private_contact", lambda **kw: True)
    status, _ = await bridge.dispatch(amo_msg_id="p1", text="hi", media=None, wa_id="447911123456",
                                      amojo=amojo, store=store)
    assert status == 403 and calls == [] and amojo.statuses[-1][1] == -1

    monkeypatch.setattr(bridge, "is_private_contact", lambda **kw: False)
    status, _ = await bridge.dispatch(amo_msg_id="v1", text="izoh", media={"type": "voice", "url": "u"},
                                      wa_id="447911123456", amojo=amojo, store=store)
    assert status == 200 and calls == [{"type": "voice", "url": "u"}, None]
    assert texts[-1] == "izoh"


@pytest.mark.asyncio
async def test_concurrent_duplicate_inbound_sends_once(monkeypatch):
    import asyncio

    monkeypatch.setattr(bridge, "is_private_contact", lambda **kw: False)
    amojo, store = FakeAmoJo(), FakeStore()
    orig = amojo.send_event

    async def slow(event):
        await asyncio.sleep(0.01)
        return await orig(event)

    amojo.send_event = slow
    await asyncio.gather(bridge.handle_webhook(_webhook(), amojo, store),
                         bridge.handle_webhook(_webhook(), amojo, store))
    assert len(amojo.events) == 1


@pytest.mark.asyncio
async def test_locks_released_on_all_paths(monkeypatch):
    monkeypatch.setattr(bridge, "is_private_contact", lambda **kw: False)
    amojo, store = FakeAmoJo(), FakeStore()
    for i in range(5):
        await bridge.handle_webhook(_webhook(wamid=f"w{i}"), amojo, store)
        await bridge.handle_webhook(_webhook(wamid=f"w{i}"), amojo, store)
    assert bridge._locks == {}


@pytest.mark.asyncio
async def test_split_retry_does_not_resend_media(monkeypatch):
    monkeypatch.setenv("WA_AMO_BRIDGE_ENABLED", "1")
    monkeypatch.setattr(bridge, "is_private_contact", lambda **kw: False)
    amojo, store, calls = FakeAmoJo(), FakeStore(), []

    async def text_fails(to, text, media=None):
        calls.append(media)
        return ("wamid.m", "") if media else (None, "boom")

    monkeypatch.setattr(cloud_api, "send", text_fails)
    media = {"type": "voice", "url": "u"}
    status, _ = await bridge.dispatch(amo_msg_id="s1", text="izoh", media=media, wa_id="447911123456",
                                      amojo=amojo, store=store)
    assert status == 502

    async def ok(to, text, media=None):
        calls.append(media)
        return "wamid.t", ""

    monkeypatch.setattr(cloud_api, "send", ok)
    status, _ = await bridge.dispatch(amo_msg_id="s1", text="izoh", media=media, wa_id="447911123456",
                                      amojo=amojo, store=store)
    assert status == 200 and calls == [media, None, None]
    assert bridge._locks == {}


@pytest.mark.asyncio
async def test_requires_phone_number_id_and_msg_id(monkeypatch):
    monkeypatch.setattr(bridge, "is_private_contact", lambda **kw: False)
    monkeypatch.setenv("WHATSAPP_PHONE_NUMBER_ID", "")
    amojo = FakeAmoJo()
    assert await bridge.handle_webhook(_webhook(), amojo, FakeStore()) == (0, 0)
    monkeypatch.setenv("WA_AMO_BRIDGE_ENABLED", "1")
    status, _ = await bridge.dispatch(amo_msg_id="", text="hi", media=None, wa_id="447911123456",
                                      amojo=amojo, store=FakeStore())
    assert status == 400


def test_whatsapp_payload_detects_receiver_fallback():
    from src.api.routes import amocrm_chats

    assert amocrm_chats._is_whatsapp_payload({"message": {"receiver": {"id": "wa:447911123456"}}})
    assert not amocrm_chats._is_whatsapp_payload({"message": {"receiver": {"id": "12345"}}})
