import hashlib
import hmac
import json

import pytest

from src.services.core.crm.tg_amo_bridge.amojo_client import (
    AmoJoClient, sign_request, STATUS_ERROR,
)


def test_sign_request_matches_manual():
    body = b'{"a":1}'
    date = "Thu, 06 Nov 2026 10:00:00 GMT"
    h = sign_request("s3", "POST", "/v2/origin/custom/x", body, date=date)
    md5 = hashlib.md5(body, usedforsecurity=False).hexdigest()
    exp = hmac.new(
        b"s3",
        f"POST\n{md5}\napplication/json\n{date}\n/v2/origin/custom/x".encode(),
        hashlib.sha1,
    ).hexdigest()
    assert h["X-Signature"] == exp and h["Content-MD5"] == md5


def _client():
    return AmoJoClient("amojo-uuid", "chan", "secret", scope_id="chan_amojo-uuid")


def test_incoming_event_shape():
    ev = _client().build_message_event(
        conversation_id="42", sender_id="42", sender_name="Ali", text="salom", phone="+998901112233"
    )
    p = ev["payload"]
    assert ev["event_type"] == "new_message"
    assert p["sender"]["profile"]["phone"] == "+998901112233"
    assert p["message"] == {"type": "text", "text": "salom"}
    assert "receiver" not in p


def test_manager_event_moves_to_receiver():
    ev = _client().build_message_event(
        conversation_id="42", sender_id="42", sender_name="Ali", text="x", is_manager=True, silent=True
    )
    p = ev["payload"]
    assert p["receiver"]["id"] == "42" and p["silent"] is True
    assert p["sender"]["id"] != "42"  # amoJo 400s on receiver without sender


def test_empty_message_rejected():
    with pytest.raises(ValueError):
        _client().build_message_event(conversation_id="1", sender_id="1", sender_name="A", text="")


def test_source_omitted_by_default(monkeypatch):
    monkeypatch.delenv("TG_AMO_SOURCES_ENABLED", raising=False)
    assert not inbound._sources_enabled()


def test_media_event_and_invalid_type():
    c = _client()
    ev = c.build_message_event(
        conversation_id="1", sender_id="1", sender_name="A",
        media_type="picture", media_url="https://x/y.jpg", file_name="y.jpg", file_size=10,
    )
    assert ev["payload"]["message"]["type"] == "picture"
    with pytest.raises(ValueError):
        c.build_message_event(conversation_id="1", sender_id="1", sender_name="A", media_type="gif")


@pytest.mark.asyncio
async def test_connect_and_status_use_signed_post(monkeypatch):
    calls = []

    class Resp:
        status_code = 200
        content = b"{}"

        def json(self):
            return {"scope_id": "chan_amojo"}

    class FakeHttp:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, content, headers):
            calls.append((url, json.loads(content), headers))
            return Resp()

    monkeypatch.setattr(
        "src.services.core.crm.tg_amo_bridge.amojo_client.httpx.AsyncClient", FakeHttp
    )
    c = AmoJoClient("amojo-uuid", "chan", "secret")
    assert await c.connect() == "chan_amojo"
    assert calls[0][0].endswith("/v2/origin/custom/chan/connect")
    assert await c.send_status("m1", STATUS_ERROR, "boom")
    assert calls[1][0].endswith("/v2/origin/custom/chan_amojo/m1/delivery_status")
    assert calls[1][1]["error"] == "boom" and "X-Signature" in calls[1][2]


# ---- stage 2: store / outbound / inbound -------------------------------

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from src.services.core.crm.tg_amo_bridge import accounts, inbound, outbound
from src.services.core.crm.tg_amo_bridge.store import MessageStore


class FakePool:
    """In-memory sqlite standing in for db_pool."""

    def __init__(self):
        import sqlite3
        self.c = sqlite3.connect(":memory:")

    async def execute(self, q, params=None):
        cur = self.c.execute(q, params or [])
        rows = cur.fetchall()
        self.c.commit()
        return rows


def _amojo_mock():
    m = AsyncMock()
    m.scope_id = "s"
    m.build_message_event = AmoJoClient("a", "c", "x", "s").build_message_event
    m.send_event.return_value = {}
    m.send_status.return_value = True
    return m


@pytest.mark.asyncio
async def test_store_roundtrip():
    s = MessageStore(FakePool())
    await s.record("a1", 7, "owner", 42, "tg_in")
    assert await s.has_amo_msg("a1") and await s.has_tg_msg("owner", 7)
    assert await s.amo_id_for_tg("owner", 7) == "a1"
    assert not await s.has_tg_msg("owner", 8)


@pytest.mark.asyncio
async def test_outbound_dispatch_sends_and_dedups(monkeypatch):
    monkeypatch.setattr(outbound, "_MIN_INTERVAL", 0)
    tg = AsyncMock()
    tg.send_message.return_value = SimpleNamespace(id=99)
    acc = accounts.Account("owner", "O", "oisha-tg-owner", lambda: tg)
    monkeypatch.setattr(accounts, "_ACCOUNTS", {"owner": acc})
    monkeypatch.setattr(accounts, "OWNER", acc)
    store, amojo = MessageStore(FakePool()), _amojo_mock()
    data = {"message": {"msg_id": "m1", "text": "salom", "conversation": {"client_id": "42"}}}
    status, body = await outbound.dispatch(data, amojo, store)
    assert status == 200 and body["msg_id"] == "m1"
    tg.send_message.assert_awaited_once_with(42, "salom")
    assert await store.has_tg_msg("owner", 99)
    status, body = await outbound.dispatch(data, amojo, store)
    assert body.get("duplicate") and tg.send_message.await_count == 1


@pytest.mark.asyncio
async def test_outbound_refills_entity_cache_after_restart(monkeypatch):
    """Bare-id send fails on a cold StringSession; dialogs refresh must rescue it."""
    monkeypatch.setattr(outbound, "_MIN_INTERVAL", 0)
    cached = set()

    class ColdClient:
        def __init__(self):
            self.sent = []

        async def get_input_entity(self, peer):
            if peer not in cached:
                raise ValueError("Could not find the input entity")
            return peer

        async def get_dialogs(self, limit=None):
            cached.add(42)

        async def send_message(self, peer, text):
            await self.get_input_entity(peer)
            self.sent.append((peer, text))
            return SimpleNamespace(id=7)

    tg = ColdClient()
    acc = accounts.Account("owner", "O", "oisha-tg-owner", lambda: tg)
    monkeypatch.setattr(accounts, "_ACCOUNTS", {"owner": acc})
    monkeypatch.setattr(accounts, "OWNER", acc)
    store, amojo = MessageStore(FakePool()), _amojo_mock()
    data = {"message": {"msg_id": "m2", "text": "salom", "conversation": {"client_id": "42"}}}
    assert (await outbound.dispatch(data, amojo, store))[0] == 200
    assert tg.sent == [(42, "salom")]

    # Unknown everywhere (no dialog, no stored username): still a clean 502, not a crash.
    data = {"message": {"msg_id": "m3", "text": "x", "conversation": {"client_id": "77"}}}
    assert (await outbound.dispatch(data, amojo, store))[0] == 502
    amojo.send_status.assert_awaited_with("m3", STATUS_ERROR, "ValueError")


@pytest.mark.asyncio
async def test_outbound_rejects_bad_input():
    store, amojo = MessageStore(FakePool()), _amojo_mock()
    assert (await outbound.dispatch({"message": {"text": "x"}}, amojo, store))[0] == 200
    bad = {"message": {"text": "x", "conversation": {"client_id": "-5"}}}
    assert (await outbound.dispatch(bad, amojo, store))[0] == 400


def _event(out=False, text="hi", chat_id=42, msg_id=5):
    sender = SimpleNamespace(first_name="Ali", last_name=None, username="ali", phone="998901", bot=False)
    return SimpleNamespace(
        is_private=True, out=out, chat_id=chat_id,
        message=SimpleNamespace(id=msg_id, raw_text=text, voice=None, photo=None, document=None, media=None),
        get_sender=AsyncMock(return_value=sender),
    )


ACC = accounts.Account("owner", "O", "oisha-tg-owner", lambda: None)


@pytest.mark.asyncio
async def test_inbound_client_message_forwarded():
    store, amojo = MessageStore(FakePool()), _amojo_mock()
    assert await inbound.handle_message(_event(), ACC, amojo, store)
    ev = amojo.send_event.await_args.args[0]["payload"]
    assert ev["sender"]["id"] == "42" and ev["silent"] is False
    assert await store.has_tg_msg("owner", 5)


@pytest.mark.asyncio
async def test_inbound_manager_reply_silent_and_echo_skipped(monkeypatch):
    monkeypatch.setattr(inbound, "_ECHO_GRACE_SECONDS", 0)
    store, amojo = MessageStore(FakePool()), _amojo_mock()
    assert await inbound.handle_message(_event(out=True, msg_id=6), ACC, amojo, store)
    ev = amojo.send_event.await_args.args[0]["payload"]
    assert ev["silent"] is True and ev["receiver"]["id"] == "42"
    assert ev["sender"]["id"] == "oisha-tg-owner" and "source" not in ev
    await store.record("amo-x", 7, "owner", 42, "amo_out")  # sent on amoCRM's request
    amojo.send_event.reset_mock()
    assert not await inbound.handle_message(_event(out=True, msg_id=7), ACC, amojo, store)
    amojo.send_event.assert_not_awaited()


@pytest.mark.asyncio
async def test_inbound_filters():
    store, amojo = MessageStore(FakePool()), _amojo_mock()
    ev = _event(); ev.is_private = False
    assert not await inbound.handle_message(ev, ACC, amojo, store)
    assert not await inbound.handle_message(_event(text=""), ACC, amojo, store)
    skip = AsyncMock(return_value=(True, "mijoz emas"))
    assert not await inbound.handle_message(_event(), ACC, amojo, store, is_non_client=skip)
    amojo.send_event.assert_not_awaited()


@pytest.mark.asyncio
async def test_resolve_amojo_id_from_crm(monkeypatch):
    from src.services.core.crm.tg_amo_bridge import runtime

    monkeypatch.delenv("AMOCRM_AMOJO_ID", raising=False)
    seen = {}

    class R:
        status_code = 200
        def json(self): return {"amojo_id": "uuid-123"}

    def fake_get(url, params=None, headers=None, timeout=None):
        seen.update(url=url, params=params)
        return R()

    monkeypatch.setattr("requests.get", fake_get)
    crm = SimpleNamespace(base_url="https://x.amocrm.ru", _get_headers=lambda: {"Authorization": "t"})
    assert await runtime.resolve_amojo_id(crm) == "uuid-123"
    assert seen["params"] == {"with": "amojo_id"}
    import os
    assert os.environ["AMOCRM_AMOJO_ID"] == "uuid-123"
    monkeypatch.delenv("AMOCRM_AMOJO_ID", raising=False)
    assert await runtime.resolve_amojo_id(None) is None


@pytest.mark.asyncio
async def test_start_from_app_ctx_noop_when_disabled(monkeypatch):
    from src.services.core.crm.tg_amo_bridge import runtime

    monkeypatch.delenv("TG_AMO_BRIDGE_ENABLED", raising=False)
    assert await runtime.start_from_app_ctx() is False


@pytest.mark.asyncio
async def test_start_from_app_ctx_never_raises(monkeypatch):
    from src.services.core.crm.tg_amo_bridge import runtime

    monkeypatch.setenv("TG_AMO_BRIDGE_ENABLED", "1")
    monkeypatch.setattr(runtime, "start", AsyncMock(side_effect=RuntimeError("boom")))
    assert await runtime.start_from_app_ctx() is False


def test_manager_message_uses_ref_id_sender():
    from src.services.core.crm.tg_amo_bridge.amojo_client import AmoJoClient

    c = AmoJoClient("acc", "chan", "secret", scope_id="s")
    ev = c.build_message_event(
        conversation_id="1", sender_id="1", sender_name="Client", text="hi",
        is_manager=True, manager_ref_id="uuid-mgr",
    )
    p = ev["payload"]
    assert p["sender"] == {"ref_id": "uuid-mgr"}
    assert p["receiver"]["id"] == "1"


def test_amojo_profile_phone_gets_plus_prefix():
    from src.services.core.crm.tg_amo_bridge.amojo_client import AmoJoClient, format_profile_phone

    assert format_profile_phone("998970001055") == "+998970001055"
    assert format_profile_phone("+998 97 000-10-55") == "+998970001055"
    assert format_profile_phone("") is None
    ev = AmoJoClient("a", "c", "s").build_message_event(
        conversation_id="1", sender_id="1", sender_name="X", text="hi", phone="998970001055"
    )
    assert ev["payload"]["sender"]["profile"]["phone"] == "+998970001055"


def test_media_upload_retries_transient_ssl_error(monkeypatch, tmp_path):
    import ssl
    import sys
    import types

    from src.services.core.crm.tg_amo_bridge import media as m

    http_mod = types.ModuleType("googleapiclient.http")
    http_mod.MediaFileUpload = lambda *a, **k: object()
    monkeypatch.setitem(sys.modules, "googleapiclient.http", http_mod)

    calls = {"n": 0, "clients": 0}

    class _Req:
        def execute(self):
            calls["n"] += 1
            if calls["n"] == 1:
                raise ssl.SSLEOFError("EOF occurred in violation of protocol")
            return {"id": "drive123"}

    class _Empty:
        def execute(self):
            return {"files": []}

    class _Files:
        def create(self, **_):
            return _Req()

        def list(self, **_):
            return _Empty()

    class _Svc:
        def files(self):
            return _Files()

    def fake_drive():
        if getattr(m._drive_local, "sync", None) is None:
            calls["clients"] += 1
            m._drive_local.sync = types.SimpleNamespace(service=_Svc())
        return m._drive_local.sync

    monkeypatch.setattr(m, "_drive", fake_drive)
    monkeypatch.setattr(m, "_find_or_create_folder", lambda *a, **k: "folder")
    monkeypatch.setattr(m.time, "sleep", lambda *_: None)
    monkeypatch.setenv("TG_AMO_MEDIA_FOLDER_ID", "root")
    m._drive_local.sync = None

    f = tmp_path / "v.ogg"
    f.write_bytes(b"x")
    assert m._upload_sync(str(f), "v.ogg", "audio/ogg", 42) == "drive123"
    assert calls["n"] == 2 and calls["clients"] == 2


def test_media_upload_reuses_file_committed_before_lost_response(monkeypatch, tmp_path):
    import ssl
    import sys
    import types

    from src.services.core.crm.tg_amo_bridge import media as m

    http_mod = types.ModuleType("googleapiclient.http")
    http_mod.MediaFileUpload = lambda *a, **k: object()
    monkeypatch.setitem(sys.modules, "googleapiclient.http", http_mod)
    creates = {"n": 0}

    class _Create:
        def execute(self):
            creates["n"] += 1
            raise ssl.SSLEOFError("response lost after commit")

    class _Found:
        def execute(self):
            return {"files": [{"id": "already"}]}

    class _Files:
        def create(self, **_):
            return _Create()

        def list(self, **_):
            return _Found()

    svc = types.SimpleNamespace(files=lambda: _Files())
    monkeypatch.setattr(m, "_drive", lambda: types.SimpleNamespace(service=svc))
    monkeypatch.setattr(m, "_find_or_create_folder", lambda *a, **k: "folder")
    monkeypatch.setattr(m.time, "sleep", lambda *_: None)
    monkeypatch.setenv("TG_AMO_MEDIA_FOLDER_ID", "root")

    f = tmp_path / "v.ogg"
    f.write_bytes(b"x")
    assert m._upload_sync(str(f), "v.ogg", "audio/ogg", 42) == "already"
    assert creates["n"] == 1


def test_drive_retry_treats_dns_errors_as_transient():
    import socket

    from src.services.core.crm.tg_amo_bridge.drive_retry import is_transient

    class ServerNotFoundError(Exception):
        pass

    assert is_transient(socket.gaierror("temporary failure"))
    assert is_transient(ServerNotFoundError("dns"))
    assert not is_transient(ValueError("bad"))
