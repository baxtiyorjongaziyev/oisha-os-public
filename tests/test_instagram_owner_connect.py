from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient

from scripts import instagram_owner_connect as connect


def begin(monkeypatch):
    monkeypatch.setenv("META_APP_ID", "123")
    client = TestClient(connect.app, base_url=connect.ORIGIN, follow_redirects=False)
    assert client.get(connect.ROOT).headers["cache-control"] == "no-store"
    response = client.get(connect.ROOT + "start")
    url = urlparse(response.headers["location"])
    assert url.hostname == "www.facebook.com"
    params = parse_qs(url.query)
    assert params["redirect_uri"] == [connect.CALLBACK]
    assert "instagram_manage_messages" in params["scope"][0]
    assert "HttpOnly" in response.headers["set-cookie"]
    return client, params["state"][0]


def test_owner_bound_single_use(monkeypatch):
    client, state = begin(monkeypatch)
    calls = []
    monkeypatch.setattr(connect, "verify", lambda code: calls.append(code) or True)
    params = {"code": "example", "state": state}
    other = TestClient(connect.app, base_url=connect.ORIGIN)
    assert other.get(connect.CALLBACK, params=params).status_code == 403
    nonce = client.cookies[connect.COOKIE]
    assert client.get(connect.CALLBACK, params=params).status_code == 200
    assert not connect.consume(state, nonce)
    assert calls == ["example"]


def test_declined_or_stale(monkeypatch):
    client, state = begin(monkeypatch)
    monkeypatch.setattr(connect, "verify", lambda _: 1 / 0)
    assert client.get(connect.CALLBACK, params={"state": state, "error": "rejected"}).status_code == 403
    client, state = begin(monkeypatch)
    connect._pending[state] = (client.cookies[connect.COOKIE], 0)
    assert client.get(connect.CALLBACK, params={"state": state, "code": "example"}).status_code == 403


def test_only_linked_inbox(monkeypatch):
    from types import SimpleNamespace

    from src.settings import settings

    monkeypatch.setenv("META_APP_ID", "123")
    monkeypatch.setattr(settings, "META_INSTAGRAM_USER_ID", "123")
    monkeypatch.setattr(settings, "META_APP_SECRET", SimpleNamespace(get_secret_value=lambda: "sample"))
    monkeypatch.setattr(connect.requests, "post", lambda *a, **kw: SimpleNamespace(
        status_code=200, json=lambda: {"access_token": "example"}))
    calls = []

    def read(path, token, **params):
        calls.append(path)
        if path == "me/accounts":
            return {"data": [{"instagram_business_account": {"id": "456"}},
                             {"id": "789", "instagram_business_account": {"id": "123"}, "access_token": "test"}]}
        return {"data": []}

    monkeypatch.setattr(connect, "graph", read)
    assert connect.verify("test")
    assert calls == ["me/accounts", "789/conversations"]
