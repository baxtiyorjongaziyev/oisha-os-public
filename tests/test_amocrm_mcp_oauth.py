import base64
import hashlib
import json
from urllib.parse import parse_qs, urlsplit

import pytest
from starlette.testclient import TestClient

from src.services.core.amocrm_mcp.oauth import OwnerApprovedOAuth
from src.services.core.amocrm_mcp.server import AmoCRMReadService, build_app

BASE = "https://oisha.jonbranding.uz/amocrm"
CALLBACK = "https://claude.ai/api/mcp/auth_callback"
SECRET = "s" * 40
H = {"accept": "application/json, text/event-stream", "content-type": "application/json"}
INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
    "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}
LIST = {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}


class FakeClient:
    async def get(self, path, params=None):
        return {}


@pytest.fixture
def setup(tmp_path):
    sent = []
    auth = OwnerApprovedOAuth(str(tmp_path / "o.sqlite"), BASE, static_secret=SECRET,
                              notify=lambda text, button, url: sent.append(url) or True)
    app = build_app(SECRET, AmoCRMReadService(FakeClient()), None, oauth=auth)
    with TestClient(app, base_url="https://oisha.jonbranding.uz") as c:
        yield c, auth, sent


def _pkce():
    verifier = "v" * 64
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return verifier, challenge


def _register(c, redirect=CALLBACK):
    return c.post("/register", json={"redirect_uris": [redirect], "client_name": "Claude",
                                     "token_endpoint_auth_method": "none",
                                     "grant_types": ["authorization_code", "refresh_token"],
                                     "response_types": ["code"]})


def _authorize(c, client_id, challenge):
    return c.get("/authorize", params={
        "response_type": "code", "client_id": client_id, "redirect_uri": CALLBACK,
        "code_challenge": challenge, "code_challenge_method": "S256", "state": "xyz",
        "resource": BASE + "/mcp"}, follow_redirects=False)


def _approve_key(url):
    return parse_qs(urlsplit(url).query)["a"][0]


def test_unauthenticated_mcp_is_401_with_metadata_hint(setup):
    c, _, _ = setup
    r = c.post("/mcp", json=INIT, headers=H)
    assert r.status_code == 401
    assert "oauth-protected-resource/amocrm/mcp" in r.headers.get("www-authenticate", "")
    meta = c.get("/.well-known/oauth-authorization-server").json()
    assert meta["issuer"].rstrip("/") == BASE and meta["authorization_endpoint"] == BASE + "/authorize"
    pr = c.get("/.well-known/oauth-protected-resource/amocrm/mcp").json()
    assert pr["resource"] == BASE + "/mcp"


def test_registration_rejects_foreign_callback(setup):
    c, _, _ = setup
    assert _register(c, "https://evil.example/cb").status_code == 400


def test_full_flow_owner_approves_then_tools_work(setup):
    c, auth, sent = setup
    client_id = _register(c).json()["client_id"]
    verifier, challenge = _pkce()
    r = _authorize(c, client_id, challenge)
    assert r.status_code == 302 and "/oauth/wait?request=" in r.headers["location"]
    wait_path = urlsplit(r.headers["location"]).path.replace("/amocrm", "", 1)
    wait_query = urlsplit(r.headers["location"]).query
    assert len(sent) == 1
    # Before approval the wait page only waits.
    w = c.get(f"{wait_path}?{wait_query}", follow_redirects=False)
    assert w.status_code == 200 and "Telegram" in w.text
    key = _approve_key(sent[0])
    page = c.get("/oauth/approve", params={"a": key})
    assert page.status_code == 200 and "Tasdiqlash" in page.text
    # A GET (e.g. a link preview) must not approve.
    assert c.get(f"{wait_path}?{wait_query}", follow_redirects=False).status_code == 200
    assert "Tayyor" in c.post("/oauth/approve", data={"a": key, "decision": "allow"}).text
    w = c.get(f"{wait_path}?{wait_query}", follow_redirects=False)
    assert w.status_code == 303 and w.headers["location"].startswith(CALLBACK)
    q = parse_qs(urlsplit(w.headers["location"]).query)
    assert q["state"] == ["xyz"]
    tok = c.post("/token", data={"grant_type": "authorization_code", "code": q["code"][0],
                                 "redirect_uri": CALLBACK, "client_id": client_id,
                                 "code_verifier": verifier, "resource": BASE + "/mcp"}).json()
    assert "access_token" in tok and "refresh_token" in tok
    bearer = {**H, "authorization": f"Bearer {tok['access_token']}"}
    assert c.post("/mcp", json=INIT, headers=bearer).status_code == 200
    names = {t["name"] for t in c.post("/mcp", json=LIST, headers=bearer).json()["result"]["tools"]}
    assert "list_leads_by_seller" in names and not any("delete" in n for n in names)
    # The approval link works once.
    assert "eskirgan" in c.post("/oauth/approve", data={"a": key, "decision": "allow"}).text
    # Refresh rotates the refresh token.
    new = c.post("/token", data={"grant_type": "refresh_token", "client_id": client_id,
                                 "refresh_token": tok["refresh_token"]}).json()
    assert new["refresh_token"] != tok["refresh_token"]
    # Revoke-all cuts every grant.
    auth.revoke_all()
    assert c.post("/mcp", json=INIT, headers={**H, "authorization": f"Bearer {new['access_token']}"}
                  ).status_code == 401


def test_owner_denies(setup):
    c, _, sent = setup
    client_id = _register(c).json()["client_id"]
    r = _authorize(c, client_id, _pkce()[1])
    c.post("/oauth/approve", data={"a": _approve_key(sent[0]), "decision": "deny"})
    loc = urlsplit(r.headers["location"])
    w = c.get(loc.path.replace("/amocrm", "", 1) + "?" + loc.query, follow_redirects=False)
    assert w.status_code == 303 and "error=access_denied" in w.headers["location"]


def test_no_notification_means_no_authorization(tmp_path):
    auth = OwnerApprovedOAuth(str(tmp_path / "o.sqlite"), BASE, notify=lambda *a: False)
    app = build_app("", AmoCRMReadService(FakeClient()), None, oauth=auth)
    with TestClient(app, base_url="https://oisha.jonbranding.uz") as c:
        client_id = _register(c).json()["client_id"]
        r = _authorize(c, client_id, _pkce()[1])
        assert r.status_code in (302, 400) and "/oauth/wait" not in r.headers.get("location", "")


def test_static_secret_still_works(setup):
    c, _, _ = setup
    assert c.post(f"/k/{SECRET}/mcp", json=INIT, headers=H).status_code == 200
    assert c.post("/k/wrong/mcp", json=INIT, headers=H).status_code == 401
    assert c.post("/mcp", json=INIT, headers={**H, "authorization": f"Bearer {SECRET}"}).status_code == 200
    assert c.get("/healthz").text == "ok"


def test_portable_crm_alternate_oauth_and_exact_owner_approval(tmp_path):
    callback = "https://approved.example/oauth/callback"
    sent, writes = [], []

    class Writer:
        async def add_note(self, actor, entity_type, entity_id, text):
            writes.append((entity_id, text))
            return {"ok": True}

    auth = OwnerApprovedOAuth(str(tmp_path / "portable.sqlite"), BASE,
                              notify=lambda text, button, url: sent.append(url) or True,
                              callbacks=frozenset({callback}))
    app = build_app("", AmoCRMReadService(FakeClient()), Writer(), oauth=auth, portable=True)

    with TestClient(app, base_url="https://oisha.jonbranding.uz") as c:
        assert _register(c, callback + "/other").status_code == 400
        assert _register(c, CALLBACK).status_code == 400

        def login():
            client = _register(c, callback).json()["client_id"]
            verifier, challenge = _pkce()
            args = {"response_type": "code", "client_id": client, "redirect_uri": callback,
                    "code_challenge": challenge, "code_challenge_method": "S256",
                    "resource": BASE + "/mcp"}
            auth_response = c.get("/authorize", params=args, follow_redirects=False)
            assert auth_response.status_code == 302
            assert "approved.example" in c.get("/oauth/approve", params={"a": _approve_key(sent[-1])}).text
            c.post("/oauth/approve", data={"a": _approve_key(sent[-1]), "decision": "allow"})
            entry = urlsplit(auth_response.headers["location"])
            result = c.get(entry.path.removeprefix("/amocrm") + "?" + entry.query,
                           follow_redirects=False)
            code = parse_qs(urlsplit(result.headers["location"]).query)["code"][0]
            token = c.post("/token", data={"grant_type": "authorization_code", "code": code,
                                           "redirect_uri": callback, "client_id": client,
                                           "code_verifier": verifier, "resource": BASE + "/mcp"}).json()
            return {**H, "authorization": f"Bearer {token['access_token']}"}

        first, second = login(), login()

        def call(headers, tool, arguments):
            reply = c.post("/mcp", json={"jsonrpc": "2.0", "id": 44, "method": "tools/call",
                                        "params": {"name": tool, "arguments": arguments}},
                           headers=headers)
            assert reply.status_code == 200
            return reply.json()["result"]

        assert c.post("/mcp", json=INIT, headers=first).status_code == 200
        report = call(first, "analyze_leads", {"days": 7, "group_by": "none"})
        assert not report.get("isError", False), report
        payload = (report.get("structuredContent")
                   or json.loads(report["content"][0]["text"]))
        assert payload["total"]["count"] == 0
        data = {"entity_id": 42, "text": "<b>literal</b>", "entity_type": "leads"}
        queued = call(first, "add_note", data)["structuredContent"]
        assert queued["status"] == "pending_approval"
        op = {"operation_id": queued["operation_id"]}
        ticket = _approve_key(sent[-1])
        page = c.get("/oauth/crm-change", params={"a": ticket})
        assert "&lt;b&gt;literal&lt;/b&gt;" in page.text
        assert call(first, "apply_approved_crm_change", op)["structuredContent"]["status"] == "not_approved_or_expired"
        assert not writes
        c.post("/oauth/crm-change", data={"a": ticket, "decision": "allow"})
        assert call(second, "apply_approved_crm_change", op)["structuredContent"]["status"] == "not_approved_or_expired"
        assert not writes
        applied = call(first, "apply_approved_crm_change", op)
        assert not applied.get("isError", False), applied
        assert writes == [(42, "<b>literal</b>")]
        assert call(first, "apply_approved_crm_change", op)["structuredContent"]["status"] == "not_approved_or_expired"
        assert len(writes) == 1


def test_portable_callback_config_is_exact_and_nonempty():
    from src.services.core.amocrm_mcp.oauth import portable_callbacks

    assert portable_callbacks("https://approved.example/callback, http://127.0.0.1:37777/callback") == {
        "https://approved.example/callback", "http://127.0.0.1:37777/callback"}
    for invalid in ("", "https://*.example/cb", "https://user@host.example/cb",
                    "https://host.example/cb#fragment", "http://host.example/cb", "http://127.0.0.1/cb"):
        with pytest.raises(ValueError):
            portable_callbacks(invalid)


def test_revoke_all_ignores_invalid_portable_configuration(tmp_path, monkeypatch, capsys):
    import sqlite3
    import sys

    from scripts import run_amocrm_mcp, run_telegram_remote_mcp

    for script, env_prefix in (
        (run_amocrm_mcp, "AMOCRM_MCP"),
        (run_telegram_remote_mcp, "TELEGRAM_REMOTE_MCP"),
    ):
        db = tmp_path / f"{env_prefix}.sqlite"
        with sqlite3.connect(db) as conn:
            conn.execute("CREATE TABLE oauth (kind TEXT, key TEXT, value TEXT, expires INTEGER)")
            conn.execute("INSERT INTO oauth VALUES ('grant', 'key', '{}', 9999999999)")
        monkeypatch.setenv(f"{env_prefix}_OAUTH_DB", str(db))
        monkeypatch.setenv("AMOCRM_MCP_PORTABLE_APPROVALS", "1")
        monkeypatch.setenv("AMOCRM_MCP_CALLBACKS", "")
        monkeypatch.setenv("AMOCRM_MCP_CODEX_LOOPBACK_PORTS", "not-a-port")
        monkeypatch.setenv("TELEGRAM_MCP_PORTABLE_WORK_GROUPS", "1")
        monkeypatch.setenv("TELEGRAM_MCP_CALLBACKS", "https://*.invalid/cb")
        monkeypatch.setenv("TELEGRAM_MCP_CODEX_LOOPBACK_PORTS", "1")
        monkeypatch.setattr(sys, "argv", ["script.py", "--revoke-all"])
        capsys.readouterr()
        script.main()
        assert capsys.readouterr().out.strip() == "revoked 1 entries"
        with sqlite3.connect(db) as conn:
            assert conn.execute("SELECT COUNT(*) FROM oauth").fetchone()[0] == 0


def test_codex_loopback_keeps_registered_redirect_exact(tmp_path):
    exact = "http://127.0.0.1:40123/oauth/callback/nonceOne1234"
    alternate = "http://127.0.0.1:40123/oauth/callback/nonceTwo1234"
    notices = []
    auth = OwnerApprovedOAuth(
        str(tmp_path / "codex.sqlite"), BASE, callbacks=frozenset(), loopback_ports=frozenset({40123}),
        notify=lambda *args: notices.append(args) or True,
    )
    app = build_app("", AmoCRMReadService(FakeClient()), oauth=auth, portable=True, read_only=True)
    with TestClient(app, base_url="https://oisha.jonbranding.uz") as c:
        bad = (
            exact.replace("40123", "40124"), exact.replace("127.0.0.1", "localhost"),
            exact.replace("/oauth/callback/", "/other/callback/"), exact + "?extra=yes",
            exact + "/nested", exact.replace("nonceOne1234", "short"),
        )
        for redirect in bad:
            assert _register(c, redirect).status_code == 400, redirect
        client = _register(c, exact).json()["client_id"]
        params = {"response_type": "code", "client_id": client, "redirect_uri": alternate,
                  "code_challenge": _pkce()[1], "code_challenge_method": "S256",
                  "resource": BASE + "/mcp"}
        r = c.get("/authorize", params=params, follow_redirects=False)
        assert "/oauth/wait" not in r.headers.get("location", "")
        assert not notices
        params["redirect_uri"] = exact
        r = c.get("/authorize", params=params, follow_redirects=False)
        assert "/oauth/wait" in r.headers.get("location", "") and len(notices) == 1


@pytest.mark.parametrize("bad_uri", [
    "https://chatgpt.com/evil",
    "https://chatgpt.com/connector/oauth/",
    "https://chatgpt.com/connector/oauth/../secret",
    "https://chatgpt.com/connector/oauth/abc?next=https://evil.example",
    "https://oauth-redirect.googleusercontent.com/evil",
    "https://oauth-redirect.googleusercontent.com/r/",
    "https://oauth-redirect.googleusercontent.com/r/abc#frag",
    "http://oauth-redirect.googleusercontent.com/r/abc",
])
def test_registration_rejects_spoofed_platform_callbacks(setup, bad_uri):
    c, _, _ = setup
    assert _register(c, bad_uri).status_code == 400


@pytest.mark.parametrize("platform,redirects,origin,client_secret,req_scope", [
    (
        "ChatGPT",
        ["https://chatgpt.com/connector_platform_oauth_redirect"],
        "https://chatgpt.com",
        None,
        "amocrm offline_access",
    ),
    (
        "ChatGPT",
        ["https://chatgpt.com/connector/oauth/conn_xyz123"],
        "https://chatgpt.com",
        None,
        None,
    ),
    (
        "Gemini",
        [
            "https://oauth-redirect.googleusercontent.com/r/proj_1",
            "https://oauth-redirect-sandbox.googleusercontent.com/a/proj_1",
            "https://oauth-redirect-test.googleusercontent.com/r/proj_1",
        ],
        "https://gemini.google.com",
        "gemini_secret_123456",
        "amocrm",
    ),
])
def test_chatgpt_and_gemini_full_oauth_and_origin_flow(
    tmp_path, platform, redirects, origin, client_secret, req_scope,
):
    sent = []
    auth = OwnerApprovedOAuth(
        str(tmp_path / "multi.sqlite"), BASE, static_secret=SECRET,
        notify=lambda text, button, url: sent.append((text, url)) or True,
    )
    app = build_app(SECRET, AmoCRMReadService(FakeClient()), None, oauth=auth)
    with TestClient(app, base_url="https://oisha.jonbranding.uz") as c:
        reg_payload = {
            "redirect_uris": redirects,
            "client_name": platform,
            "token_endpoint_auth_method": "client_secret_post" if client_secret else "none",
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
        }
        if client_secret:
            reg_payload["client_secret"] = client_secret
        reg = c.post("/register", json=reg_payload)
        assert reg.status_code == 201
        reg_data = reg.json()
        client_id = reg_data["client_id"]
        verifier, challenge = _pkce()
        auth_params = {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": redirects[0],
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": "s1",
            "resource": BASE + "/mcp",
        }
        if req_scope:
            auth_params["scope"] = req_scope
        r = c.get("/authorize", params=auth_params, follow_redirects=False)
        assert r.status_code == 302
        msg_text, approve_url = sent[-1]
        assert platform in msg_text
        key = _approve_key(approve_url)
        assert platform in c.get("/oauth/approve", params={"a": key}).text
        c.post("/oauth/approve", data={"a": key, "decision": "allow"})
        loc = urlsplit(r.headers["location"])
        w = c.get(loc.path.replace("/amocrm", "", 1) + "?" + loc.query, follow_redirects=False)
        assert w.status_code == 303 and w.headers["location"].startswith(redirects[0])
        code = parse_qs(urlsplit(w.headers["location"]).query)["code"][0]
        tok_data = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirects[0],
            "client_id": client_id,
            "code_verifier": verifier,
            "resource": BASE + "/mcp",
        }
        if reg_data.get("client_secret"):
            tok_data["client_secret"] = reg_data["client_secret"]
        tok = c.post("/token", data=tok_data).json()
        assert "access_token" in tok
        headers = {**H, "authorization": f"Bearer {tok['access_token']}", "origin": origin}
        assert c.post("/mcp", json=INIT, headers=headers).status_code == 200
        tools = c.post("/mcp", json=LIST, headers=headers).json()["result"]["tools"]
        assert any(t["name"] == "search_leads" for t in tools)
        # Evil origin must still be blocked by DNS rebinding protection.
        evil = {**headers, "origin": "https://evil.example"}
        assert c.post("/mcp", json=INIT, headers=evil).status_code in (403, 421)
        if req_scope:
            refresh_data = {
                "grant_type": "refresh_token",
                "client_id": client_id,
                "refresh_token": tok["refresh_token"],
                "scope": req_scope,
            }
            if reg_data.get("client_secret"):
                refresh_data["client_secret"] = reg_data["client_secret"]
            r1 = c.post("/token", data=refresh_data)
            assert r1.status_code == 200 and "refresh_token" in r1.json()
            refresh_data["refresh_token"] = r1.json()["refresh_token"]
            r2 = c.post("/token", data=refresh_data)
            assert r2.status_code == 200 and r2.json()["refresh_token"] != r1.json()["refresh_token"]
