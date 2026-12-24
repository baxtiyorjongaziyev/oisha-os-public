"""claude.ai uchun Instagram ulagichi: faqat oʻqiydi, Meta kaliti chiqmaydi, kirish egasi tasdigʻi bilan."""
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from starlette.testclient import TestClient

from src.services.core.amocrm_mcp.oauth import OwnerApprovedOAuth
from src.services.core.instagram_mcp.reader import InstagramReader
from src.services.core.instagram_mcp.server import CONSENT, SCOPE, build_app
from tests.test_brain_mcp import CALLBACK, H, INIT, LIST, _approve_key, _pkce, _register

BASE = "https://oisha.jonbranding.uz/instagram"
KEY = "EAAsoxta"
NEXT = f"https://graph.facebook.com/x?access_token={KEY}"


class _Client:
    instagram_account_id = "17841400000000000"

    def __init__(self):
        self.calls = []

    def get_profile(self):
        return {"ok": True, "username": "sinov"}

    def list_media(self, limit, after):
        return {"ok": True, "data": [{"id": "12345"}], "paging": {"cursors": {"after": "QVFI="}, "next": NEXT}}

    def _get_json(self, path, *, params=None):
        self.calls.append((path, params))
        if path.endswith("/comments"):
            return {"ok": True, "data": [{"id": "1", "replies": {"data": [{"id": "2"}], "paging": {"next": NEXT}}}],
                    "paging": {"cursors": {"after": "x"}}}
        return {"ok": True, "paging": {"next": NEXT}, "data": [
            {"name": "reach", "values": [{"value": 7}]}, {"name": "views", "total_value": {"value": 0}}]}


@pytest.fixture
def reader():
    return InstagramReader(_Client())


def test_key_in_page_links_never_leaves_the_server(reader):
    results = [reader.posts(), reader.comments("12345"), reader.post_insights("12345"), reader.account_insights()]
    assert KEY not in json.dumps(results)
    assert results[0]["next"] == "QVFI=" and results[1]["next"] == ""  # oxirgi sahifada kursor yoʻq
    assert results[1]["data"][0]["replies"] == [{"id": "2"}]
    assert results[2]["metrics"] == {"reach": 7, "views": 0}


@pytest.mark.parametrize("bad", ["", "me", "12345/likes", "../me", "12345?fields=x", "12345\n"])
def test_only_plain_ids_reach_meta(reader, bad):
    assert not reader.comments(bad)["ok"] and not reader.post_insights(bad)["ok"]
    assert not reader.posts(5, "a&access_token=1")["ok"]
    assert reader.client.calls == []


def test_period_is_limited(reader):
    assert reader.account_insights(400)["days"] == 30 and reader.account_insights(0)["days"] == 1
    params = reader.client.calls[0][1]
    assert params["until"] - params["since"] == 30 * 86400


def test_meta_error_is_passed_on(reader):
    reader.client._get_json = lambda *_a, **_k: {"ok": False, "error": "limit"}
    assert reader.account_insights() == reader.comments("12345") == {"ok": False, "error": "limit"}


def test_access_needs_owner_approval_and_exposes_only_reads(reader, tmp_path):
    sent = []
    auth = OwnerApprovedOAuth(str(tmp_path / "o.sqlite"), BASE, scope=SCOPE, service="Instagram",
                              consent=CONSENT, notify=lambda text, button, url: sent.append(url) or True)
    with TestClient(build_app(reader, auth), base_url="https://oisha.jonbranding.uz") as c:
        assert c.get("/healthz").status_code == 200
        r = c.post("/mcp", json=INIT, headers=H)
        assert r.status_code == 401 and "oauth-protected-resource/instagram/mcp" in r.headers["www-authenticate"]
        assert c.post("/k/" + "x" * 40 + "/mcp", json=INIT, headers=H).status_code == 401
        client_id = _register(c).json()["client_id"]
        verifier, challenge = _pkce()
        r = c.get("/authorize", params={
            "response_type": "code", "client_id": client_id, "redirect_uri": CALLBACK, "code_challenge": challenge,
            "code_challenge_method": "S256", "state": "s", "resource": BASE + "/mcp"}, follow_redirects=False)
        loc = urlsplit(r.headers["location"])
        c.post("/oauth/approve", data={"a": _approve_key(sent[0]), "decision": "allow"})
        w = c.get(loc.path.replace("/instagram", "", 1) + "?" + loc.query, follow_redirects=False)
        code = parse_qs(urlsplit(w.headers["location"]).query)["code"][0]
        tok = c.post("/token", data={"grant_type": "authorization_code", "code": code, "redirect_uri": CALLBACK,
                                     "client_id": client_id, "code_verifier": verifier, "resource": BASE + "/mcp"}).json()
        bearer = {**H, "authorization": f"Bearer {tok['access_token']}"}
        tools = c.post("/mcp", json=LIST, headers=bearer).json()["result"]["tools"]
        assert {t["name"] for t in tools} == {"instagram_profile", "instagram_posts", "instagram_post_insights",
                                              "instagram_comments", "instagram_account_insights"}
        assert all(t["annotations"]["readOnlyHint"] for t in tools)
        call = {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "instagram_posts", "arguments": {}}}
        answer = json.dumps(c.post("/mcp", json=call, headers=bearer).json()["result"])
        assert "12345" in answer and KEY not in answer


def test_no_oauth_no_server(reader):
    with pytest.raises(RuntimeError):
        build_app(reader, None)


def test_deploy_exposes_only_the_loopback_port():
    root = Path(__file__).parents[1]
    unit = (root / "deploy/systemd/oisha-instagram-mcp.service").read_text(encoding="utf-8")
    nginx = (root / "deploy/nginx-instagram-mcp.conf").read_text(encoding="utf-8")
    assert "INSTAGRAM_MCP_HOST=127.0.0.1" in unit and "INSTAGRAM_MCP_PORT=8795" in unit
    assert nginx.count("127.0.0.1:8795") == 3 and "0.0.0.0" not in nginx + unit and "brain" not in nginx + unit
