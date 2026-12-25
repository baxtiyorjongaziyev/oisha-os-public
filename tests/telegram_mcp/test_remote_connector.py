import base64
import hashlib
from urllib.parse import parse_qs, urlsplit

import pytest
from mcp import types
from starlette.testclient import TestClient

from src.services.core.amocrm_mcp.oauth import OwnerApprovedOAuth
from src.services.core.telegram_mcp.gateway import GatewayService
from src.services.core.telegram_mcp.remote import (
    BATCH_SEND_TOOL, CONSENT, REQUESTER, SCOPE, STATUS_TOOL, RemoteTelegram, build_app,
)
from src.services.core.telegram_mcp.store import ApprovalStore

BASE = "https://oisha.jonbranding.uz/telegram"
CALLBACK = "https://claude.ai/api/mcp/auth_callback"
H = {"accept": "application/json, text/event-stream", "content-type": "application/json"}
INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
    "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}
READ = types.ToolAnnotations(readOnlyHint=True)
OBJ = {"type": "object", "properties": {}, "additionalProperties": True}


class FakeUpstream:
    def __init__(self):
        self.calls = []

    async def list_tools(self):
        return [types.Tool(name="list_chats", inputSchema=OBJ, annotations=READ),
                types.Tool(name="send_message", inputSchema=OBJ),
                types.Tool(name="delete_messages", inputSchema=OBJ)]

    async def call_tool(self, name, arguments):
        self.calls.append((name, arguments))
        return types.CallToolResult(content=[types.TextContent(type="text", text="chats: 2")])


class FakeNotifier:
    def __init__(self):
        self.operations = []

    async def notify(self, operation):
        self.operations.append(operation)


def _rpc(i, method, params=None):
    return {"jsonrpc": "2.0", "id": i, "method": method, "params": params or {}}


@pytest.fixture
def env(tmp_path):
    sent = []
    auth = OwnerApprovedOAuth(str(tmp_path / "o.sqlite"), BASE,
                              notify=lambda text, button, url: sent.append((text, url)) or True,
                              scope=SCOPE, service="Telegram", consent=CONSENT)
    upstream, notifier = FakeUpstream(), FakeNotifier()
    store = ApprovalStore(tmp_path / "approvals.db")
    service = GatewayService(upstream, store, notifier)
    app = build_app(RemoteTelegram(service), auth)
    with TestClient(app, base_url="https://oisha.jonbranding.uz") as c:
        yield c, sent, upstream, notifier, store


def _token(c, sent, callback=CALLBACK):
    client_id = c.post("/register", json={
        "redirect_uris": [callback], "client_name": "Claude", "token_endpoint_auth_method": "none",
        "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
    }).json()["client_id"]
    verifier = "v" * 64
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    r = c.get("/authorize", params={
        "response_type": "code", "client_id": client_id, "redirect_uri": callback,
        "code_challenge": challenge, "code_challenge_method": "S256", "state": "s",
        "resource": BASE + "/mcp"}, follow_redirects=False)
    assert r.status_code == 302
    text, url = sent[-1]
    assert "Telegram" in text
    key = parse_qs(urlsplit(url).query)["a"][0]
    page = c.get("/oauth/approve", params={"a": key}).text
    assert "Telegram" in page and "tasdig" in page
    c.post("/oauth/approve", data={"a": key, "decision": "allow"})
    loc = urlsplit(r.headers["location"])
    w = c.get(loc.path.replace("/telegram", "", 1) + "?" + loc.query, follow_redirects=False)
    code = parse_qs(urlsplit(w.headers["location"]).query)["code"][0]
    tok = c.post("/token", data={"grant_type": "authorization_code", "code": code,
                                 "redirect_uri": callback, "client_id": client_id,
                                 "code_verifier": verifier, "resource": BASE + "/mcp"}).json()
    assert tok["scope"] == SCOPE
    return {**H, "authorization": f"Bearer {tok['access_token']}"}


def test_closed_without_oauth(env):
    c, _, upstream, _, _ = env
    assert c.get("/healthz").status_code == 200
    r = c.post("/mcp", json=INIT, headers=H)
    assert r.status_code == 401
    assert "oauth-protected-resource/telegram/mcp" in r.headers.get("www-authenticate", "")
    # No static-secret path on this connector.
    assert c.post("/k/" + "x" * 40 + "/mcp", json=INIT, headers=H).status_code == 401
    assert upstream.calls == []


def test_build_app_refuses_without_oauth():
    with pytest.raises(RuntimeError):
        build_app(RemoteTelegram(GatewayService(FakeUpstream(), None, None)), None)


def test_reads_run_and_writes_wait_for_owner(env):
    c, sent, upstream, notifier, _ = env
    bearer = _token(c, sent)
    assert c.post("/mcp", json=INIT, headers=bearer).status_code == 200
    tools = c.post("/mcp", json=_rpc(2, "tools/list"), headers=bearer).json()["result"]["tools"]
    assert {t["name"] for t in tools} == {"list_chats", "send_message", "delete_messages", STATUS_TOOL, BATCH_SEND_TOOL}

    read = c.post("/mcp", json=_rpc(3, "tools/call", {"name": "list_chats", "arguments": {}}),
                  headers=bearer).json()["result"]
    assert read["content"][0]["text"] == "chats: 2"
    assert upstream.calls == [("list_chats", {})]

    # Owner, 2026-12-23: plain text from this connector goes out without a second approval.
    c.post("/mcp", json=_rpc(4, "tools/call", {
        "name": "send_message", "arguments": {"chat_id": 1, "message": "salom"}}),
        headers=bearer)
    assert upstream.calls[-1] == ("send_message", {"chat_id": 1, "message": "salom"})
    assert notifier.operations == []

    delete = c.post("/mcp", json=_rpc(5, "tools/call", {
        "name": "delete_messages", "arguments": {"chat_id": 1, "message_ids": [5]}}),
        headers=bearer).json()["result"]
    pending = delete["structuredContent"]
    assert pending["status"] == "pending_approval"
    assert upstream.calls[-1][0] == "send_message"          # delete not run
    assert len(notifier.operations) == 1
    op = notifier.operations[0]
    assert op.requester == REQUESTER and op.tool_name == "delete_messages"

    status = c.post("/mcp", json=_rpc(6, "tools/call", {
        "name": STATUS_TOOL, "arguments": {"operation_id": pending["operation_id"]}}),
        headers=bearer).json()["result"]["structuredContent"]
    assert status["status"] == "pending" and status["tool"] == "delete_messages"


async def test_status_hides_other_requesters(tmp_path):
    store = ApprovalStore(tmp_path / "a.db")
    remote = RemoteTelegram(GatewayService(FakeUpstream(), store, FakeNotifier()))
    await store.initialize()
    other = await store.create("send_message", {"chat_id": 1}, "codex", 900, risk="mutation")
    assert (await remote.status(other.id))["status"] == "not_found"
    assert (await remote.status("missing-id"))["status"] == "not_found"


async def test_portable_telegram_exposes_only_group_ops_and_gate(monkeypatch, tmp_path):
    from src.services.core.telegram_mcp import remote as module
    from src.services.core.telegram_mcp.executor import ApprovalExecutor

    group = -1001234567890
    schema = {"type": "object", "properties": {
        "chat_id": {"type": "integer"}, "limit": {"type": "integer"},
        "message": {"type": "string"}, "send_as": {"type": "string"},
        "message_ids": {"type": "array", "items": {"type": "integer"}},
    }, "required": ["chat_id"]}

    class GroupUpstream(FakeUpstream):
        async def list_tools(self):
            return [
                types.Tool(name="get_history", inputSchema=schema, annotations=READ),
                types.Tool(name="send_message", inputSchema=schema),
                types.Tool(name="delete_messages", inputSchema=schema),
                types.Tool(name="search_global", inputSchema=schema, annotations=READ),
                types.Tool(name="list_contacts", inputSchema=schema, annotations=READ),
            ]

    monkeypatch.setenv("TELEGRAM_MCP_TEAM_CHATS", str(group))
    monkeypatch.setattr(module, "_portable_requester", lambda: "portable-telegram:first")
    upstream, notifier = GroupUpstream(), FakeNotifier()
    store = ApprovalStore(tmp_path / "groups.db")
    link = RemoteTelegram(GatewayService(upstream, store, notifier), frozenset({group}))
    names = {tool.name for tool in await link.list_tools()}
    assert names == {"get_history", "send_message", "delete_messages", STATUS_TOOL}
    for tool, args in [
        ("get_history", {"chat_id": 1111111}), ("get_history", {"chat_id": "@private"}),
        ("get_history", {"chat_id": -10099999}), ("get_history", {}),
        ("search_global", {"chat_id": group}), ("list_contacts", {"chat_id": group}),
        ("send_message", {"chat_id": group, "message": "x", "send_as": "me"}),
    ]:
        with pytest.raises(PermissionError):
            await link.call_tool(tool, args)
    assert upstream.calls == [] and notifier.operations == []
    await link.call_tool("get_history", {"chat_id": group, "limit": 3})
    pending = await link.call_tool("send_message", {"chat_id": group, "message": "Salom"})
    assert upstream.calls == [("get_history", {"chat_id": group, "limit": 3})]
    assert pending["status"] == "pending_approval"
    assert notifier.operations[0].arguments["message"] == "Salom"
    deleted = await link.call_tool(
        "delete_messages", {"chat_id": group, "message_ids": [1, 2]}
    )
    assert deleted["status"] == "pending_approval"
    assert notifier.operations[-1].risk == "destructive"
    from src.services.core.telegram_mcp.approval_ui import build_approval_card

    assert "O‘CHIRISH/BLOKLASH" in build_approval_card(notifier.operations[-1])[0]
    send_card = build_approval_card(notifier.operations[0])[0]
    assert "XABAR YUBORISH UCHUN TASDIQ" in send_card
    assert "O‘CHIRISH/BLOKLASH" not in send_card
    op = pending["operation_id"]
    monkeypatch.setattr(module, "_portable_requester", lambda: "portable-telegram:other")
    assert (await link.call_tool(STATUS_TOOL, {"operation_id": op}))["status"] == "not_found"
    executor = ApprovalExecutor(store, upstream, owner_id=15)
    await executor.approve(op, 14)
    assert len(upstream.calls) == 1
    await executor.approve(op, 15)
    assert upstream.calls[-1] == ("send_message", {"chat_id": group, "message": "Salom"})
    await executor.approve(op, 15)
    assert len(upstream.calls) == 2


def test_portable_groups_require_explicit_negative_ids():
    from src.services.core.telegram_mcp.remote import portable_groups

    assert portable_groups("-1001234, -555") == {-1001234, -555}
    for invalid in ("", "me", "@group", "7777", "True", "-"):
        with pytest.raises(ValueError):
            portable_groups(invalid)


def test_portable_telegram_oauth_allows_one_configured_group(tmp_path):
    group = -1001234567890
    callback = "https://approved.example/telegram-oauth"
    sent = []
    auth = OwnerApprovedOAuth(str(tmp_path / "o.sqlite"), BASE,
                              notify=lambda text, button, url: sent.append((text, url)) or True,
                              scope=SCOPE, service="Telegram", consent="Ish guruhlari. Har amal tasdigʻi alohida.",
                              callbacks=frozenset({callback}))
    group_schema = {"type": "object", "properties": {"chat_id": {"type": "integer"}}}

    class Upstream(FakeUpstream):
        async def list_tools(self):
            return [types.Tool(name="get_history", inputSchema=group_schema, annotations=READ)]

    upstream = Upstream()
    store = ApprovalStore(tmp_path / "scoped.db")
    app = build_app(RemoteTelegram(GatewayService(upstream, store, FakeNotifier()),
                                   frozenset({group})), auth)
    with TestClient(app, base_url="https://oisha.jonbranding.uz") as c:
        headers = _token(c, sent, callback)
        p = {"name": "get_history", "arguments": {"chat_id": group}}
        reply = c.post("/mcp", json=_rpc(2, "tools/call", p), headers=headers)
        assert not reply.json()["result"].get("isError", False), reply.text
        assert upstream.calls == [("get_history", {"chat_id": group})]
        p["arguments"] = {"chat_id": -1009876543210}
        reply = c.post("/mcp", json=_rpc(3, "tools/call", p), headers=headers)
        assert reply.json()["result"]["isError"]
        assert len(upstream.calls) == 1


@pytest.mark.parametrize("platform,redirect,origin", [
    ("ChatGPT", "https://chatgpt.com/connector_platform_oauth_redirect", "https://chatgpt.com"),
    ("Gemini", "https://oauth-redirect.googleusercontent.com/r/tg_full", "https://gemini.google.com"),
])
def test_telegram_remote_allows_chatgpt_and_gemini_full_oauth(tmp_path, platform, redirect, origin):
    sent = []
    auth = OwnerApprovedOAuth(
        str(tmp_path / "tg.sqlite"), BASE,
        notify=lambda text, button, url: sent.append((text, url)) or True,
        scope=SCOPE, service="Telegram", consent=CONSENT,
    )
    upstream, notifier = FakeUpstream(), FakeNotifier()
    store = ApprovalStore(tmp_path / "approvals.db")
    app = build_app(RemoteTelegram(GatewayService(upstream, store, notifier)), auth)
    with TestClient(app, base_url="https://oisha.jonbranding.uz") as c:
        reg = c.post("/register", json={
            "redirect_uris": [redirect],
            "client_name": platform,
            "token_endpoint_auth_method": "none",
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
        })
        assert reg.status_code == 201
        client_id = reg.json()["client_id"]
        verifier = "v" * 64
        challenge = base64.urlsafe_b64encode(
            hashlib.sha256(verifier.encode()).digest()
        ).decode().rstrip("=")
        r = c.get("/authorize", params={
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": redirect,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": "s",
            "resource": BASE + "/mcp",
        }, follow_redirects=False)
        assert r.status_code == 302
        msg_text, approve_url = sent[-1]
        assert platform in msg_text
        key = parse_qs(urlsplit(approve_url).query)["a"][0]
        c.post("/oauth/approve", data={"a": key, "decision": "allow"})
        loc = urlsplit(r.headers["location"])
        w = c.get(loc.path.replace("/telegram", "", 1) + "?" + loc.query, follow_redirects=False)
        code = parse_qs(urlsplit(w.headers["location"]).query)["code"][0]
        tok = c.post("/token", data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect,
            "client_id": client_id,
            "code_verifier": verifier,
            "resource": BASE + "/mcp",
        }).json()
        bearer = {**H, "authorization": f"Bearer {tok['access_token']}", "origin": origin}
        assert c.post("/mcp", json=INIT, headers=bearer).status_code == 200
        tools = c.post("/mcp", json=_rpc(2, "tools/list"), headers=bearer).json()["result"]["tools"]
        assert {t["name"] for t in tools} == {"list_chats", "send_message", "delete_messages", STATUS_TOOL, BATCH_SEND_TOOL}
        evil = {**bearer, "origin": "https://evil.example"}
        assert c.post("/mcp", json=INIT, headers=evil).status_code in (403, 421)


def test_inline_photo_preserved_through_owner_oauth_endpoint(env, monkeypatch):
    c, sent, upstream, notifier, _ = env
    jpeg = b"\xff\xd8\xff\xe0" + b"x" * 32 + b"\xff\xd9"
    image = types.ImageContent(
        type="image", data=base64.b64encode(jpeg).decode("ascii"), mimeType="image/jpeg",
        annotations=types.Annotations(audience=["assistant", "user"]),
    )
    photo_schema = {
        "type": "object",
        "properties": {"chat_id": {"type": "integer"}, "message_id": {"type": "integer"}},
        "required": ["chat_id", "message_id"], "additionalProperties": False,
    }
    async def list_tools():
        return [types.Tool(name="read_media", inputSchema=photo_schema, annotations=READ)]

    async def call_tool(name, arguments):
        upstream.calls.append((name, arguments))
        return types.CallToolResult(content=[types.TextContent(type="text", text="photo metadata"), image])

    monkeypatch.setattr(upstream, "list_tools", list_tools)
    monkeypatch.setattr(upstream, "call_tool", call_tool)
    args = {"chat_id": -1001234567890, "message_id": 108}
    rpc = _rpc(3, "tools/call", {"name": "read_media", "arguments": args})
    assert c.post("/mcp", json=rpc, headers=H).status_code == 401
    assert upstream.calls == []
    bearer = _token(c, sent)
    assert c.post("/mcp", json=INIT, headers=bearer).status_code == 200
    resp = c.post("/mcp", json=rpc, headers=bearer).json()["result"]
    assert resp["content"][0]["text"] == "photo metadata"
    assert resp["content"][1]["type"] == "image"
    assert base64.b64decode(resp["content"][1]["data"]) == jpeg
    assert "assistant" in resp["content"][1]["annotations"]["audience"]
    assert upstream.calls == [("read_media", args)]
    assert notifier.operations == []


def test_read_media_requires_trusted_read_annotation():
    from src.services.core.telegram_mcp.policy import classify_tool

    assert classify_tool("read_media", READ).automatic
    assert not classify_tool("read_media", None).automatic
    assert not classify_tool("read_media", types.ToolAnnotations(readOnlyHint=False)).automatic
    assert not classify_tool("read_video", READ).automatic


async def test_photo_not_added_to_portable_group_scope(tmp_path, monkeypatch):
    from src.services.core.telegram_mcp import remote as module

    class PhotoUpstream(FakeUpstream):
        async def list_tools(self):
            return [types.Tool(name="read_media", inputSchema={
                "type": "object", "properties": {
                    "chat_id": {"type": "integer"}, "message_id": {"type": "integer"},
                }, "required": ["chat_id", "message_id"],
            }, annotations=READ)]

    monkeypatch.setattr(module, "_portable_requester", lambda: "portable-telegram:test")
    upstream, notifier = PhotoUpstream(), FakeNotifier()
    remote = RemoteTelegram(GatewayService(upstream, ApprovalStore(tmp_path / "p.sqlite"), notifier),
                            frozenset({-1001234567890}))
    assert "read_media" not in {tool.name for tool in await remote.list_tools()}
    with pytest.raises(PermissionError):
        await remote.call_tool("read_media", {"chat_id": -1001234567890, "message_id": 108})
    assert upstream.calls == [] and notifier.operations == []
