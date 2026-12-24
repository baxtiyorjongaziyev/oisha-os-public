import asyncio
import base64
import hashlib
import json
import time
from urllib.parse import parse_qs, urlsplit

from starlette.testclient import TestClient

from scripts.run_gemini_telegram_mcp import MCP_PATH, OAuthStore, server_for
from src.services.core.telegram_mcp import gemini_task
from src.services.core.telegram_mcp.gemini_task import in_task_topic, topic_messages


def test_task_messages_require_visible_ancestry_to_task():
    messages = [
        {"id": 555, "text": "Task root"},
        {"id": 556, "reply_to": 555, "text": "Task reply"},
        {"id": 557, "text": "Another topic"},
        {"id": 558, "reply_to": 557, "text": "Other reply"},
        {"id": 559, "reply_to": 556, "text": "Nested Task reply"},
        {"id": 561, "reply_to": 560, "text": "Unknown ancestry"},
    ]
    assert [row["message_id"] for row in topic_messages(messages)] == [559, 556, 555]


def test_quiet_topic_is_read_back_from_its_own_last_activity(monkeypatch):
    calls = {}

    class Upstream:
        def __init__(self, url):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

        async def call_tool(self, name, arguments):
            calls[name] = arguments
            if name == "get_message_link":
                text = f"Link: https://t.me/c/9000001001/555/{arguments['message_id']}"
            else:
                text = json.dumps({"results": {
                    "list_topics": [{"id": 555, "title": "Task",
                                     "last_activity": "2026-10-27T07:53:53+00:00"}],
                    "get_message_context": [{"id": 555, "text": "Task root"}],
                    "list_messages": [{"id": 900, "reply_to": 555, "text": "October task"}],
                }[name]})
            block = type("Block", (), {"text": text})()
            return type("Response", (), {
                "isError": False, "content": [block], "structuredContent": None,
            })()

    class Server:
        def tool(self, **kwargs):
            return lambda function: setattr(self, "read", function)

    monkeypatch.setattr(gemini_task, "UpstreamClient", Upstream)
    server = Server()
    gemini_task.register_task_tools(server)
    result = asyncio.run(server.read())

    assert [row["message_id"] for row in result["messages"]] == [900, 555]
    assert result["last_activity"].startswith("2026-10-27")
    assert calls["list_messages"]["to_date"] == "2026-10-27"


def test_approval_is_required_and_consumed_once(tmp_path):
    store = OAuthStore(tmp_path / "oauth.db", "https://oisha.jonbranding.uz")
    key = "test-request"
    store.put("pending", key, {
        "client_id": "synthetic-client",
        "redirect_uri": "https://oauth-redirect.googleusercontent.com/a/test",
        "redirect_uri_provided_explicitly": True,
        "code_challenge": "synthetic-challenge",
        "state": "synthetic-state",
    }, 60)
    assert store.approval_response(key) is None
    assert store.approve(key)
    assert not store.approve(key)
    assert store.approval_response(key).startswith(
        "https://oauth-redirect.googleusercontent.com/a/test?code="
    )
    assert store.approval_response(key) is None


def test_grant_revocation_invalidates_all_access_tokens(tmp_path):
    store = OAuthStore(tmp_path / "oauth.db", "https://oisha.jonbranding.uz")
    grant = "synthetic-grant"
    client = type("Client", (), {"client_id": "synthetic-client"})()
    with store.db() as conn:
        store.put("grant", grant, {"client_id": client.client_id}, 60, conn)
        first = store.issue_access_token(client, grant, "synthetic-refresh", conn)
        second = store.issue_access_token(client, grant, "synthetic-refresh", conn)
    access = asyncio.run(store.load_access_token(first.access_token))
    assert access is not None
    asyncio.run(store.revoke_token(access))
    assert asyncio.run(store.load_access_token(second.access_token)) is None


def test_cross_topic_reply_is_rejected_by_telegram_thread_link():
    class Upstream:
        def __init__(self, text, is_error=False):
            block = type("Block", (), {"text": text})()
            self.response = type("Response", (), {"isError": is_error, "content": [block]})()

        async def call_tool(self, name, arguments):
            assert name == "get_message_link" and arguments["thread"] is True
            return self.response

    def check(text, **kwargs):
        return asyncio.run(in_task_topic(Upstream(text, **kwargs), 600))

    assert check("Link: https://t.me/c/9000001001/555/600\nHTML: x")
    assert not check("Link: https://t.me/c/9000001001/115/600")
    assert not check("Link: https://t.me/c/9000001001/555/6001")
    assert not check("Link: https://t.me/c/9000001001/600")
    assert not check("Link: https://t.me/c/9000001001/555/600", is_error=True)


def test_http_oauth_flow_is_scoped_and_read_only(tmp_path, monkeypatch):
    origin = "https://oisha.jonbranding.uz"
    callback = "https://oauth-redirect.googleusercontent.com/r/test"
    store = OAuthStore(tmp_path / "oauth.db", origin)
    server = server_for(store)
    tools = asyncio.run(server.list_tools())
    assert [tool.name for tool in tools] == ["read_sales_task"]
    assert tools[0].annotations.readOnlyHint is True
    with TestClient(server.streamable_http_app(), base_url=origin, follow_redirects=False) as http:
        assert http.post(MCP_PATH, json={}).status_code == 401
        metadata = {"grant_types": ["authorization_code", "refresh_token"]}
        for bad in ("https://evil.example/r/x", "https://oauth-redirect.googleusercontent.com.evil.example/r/x",
                    "https://u@oauth-redirect.googleusercontent.com/r/x", "http://oauth-redirect.googleusercontent.com/r/x"):
            assert http.post("/register", json={**metadata, "redirect_uris": [bad]}).status_code == 400
        client = http.post("/register", json={**metadata, "redirect_uris": [callback]}).json()
        credentials = {"client_id": client["client_id"], "client_secret": client["client_secret"]}
        verifier = "v" * 64
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        query = {"client_id": client["client_id"], "redirect_uri": callback, "response_type": "code",
                 "state": "s", "code_challenge_method": "S256"}

        def new_code():
            response = http.get("/authorize", params={**query, "code_challenge": challenge})
            pairing = response.headers["location"]
            request_code = parse_qs(urlsplit(pairing).query)["request"][0]
            page = http.get(pairing).text
            assert "Waiting for the owner" in page and request_code in page
            assert store.approve(request_code)
            target = http.get(pairing).headers["location"]
            assert target.startswith(callback)
            return parse_qs(urlsplit(target).query)["code"][0]

        def token(**fields):
            return http.post("/token", data={**credentials, **fields})

        assert "error=invalid_request" in http.get("/authorize", params=query).headers["location"]
        exchange = {"grant_type": "authorization_code", "redirect_uri": callback}
        code = new_code()
        assert token(**exchange, code=code, code_verifier="w" * 64).status_code >= 400
        issued = token(**exchange, code=code, code_verifier=verifier)
        assert issued.status_code == 200
        assert token(**exchange, code=code, code_verifier=verifier).status_code >= 400

        # Refreshing late in the registration's life must extend the registration too.
        real_time = time.time
        monkeypatch.setattr(time, "time", lambda: real_time() + 89 * 86400)
        refresh = {"grant_type": "refresh_token", "refresh_token": issued.json()["refresh_token"]}
        assert token(**refresh).status_code == 200
        monkeypatch.setattr(time, "time", lambda: real_time() + 170 * 86400)
        latest = token(**refresh)
        assert latest.status_code == 200
        access = latest.json()["access_token"]
        assert asyncio.run(store.load_access_token(access)) is not None
        assert http.post("/revoke", data={**credentials, "token": access}).status_code == 200
        assert asyncio.run(store.load_access_token(access)) is None
        assert token(**refresh).status_code >= 400
