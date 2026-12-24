"""Use synthetic, ephemeral website credentials in an isolated app."""
import hashlib
import secrets
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.requests import HTTPConnection

from src.api import security, website_identity
from src.api.rbac import Permission, has_permission
from src.api.routes import website_storage


@pytest.fixture
def credentials(tmp_path, monkeypatch):
    path = tmp_path / "synthetic.sha256"
    monkeypatch.setattr(website_identity, "_VERIFIER", path)
    value = "jbweb_" + secrets.token_urlsafe(48)
    path.write_bytes(hashlib.sha256(value.encode()).hexdigest().encode())
    return path, {"Authorization": "Bearer " + value}


def test_only_storage_permission_with_dedicated_identity(credentials):
    _, headers = credentials
    scope = {
        "type": "http", "method": "POST", "path": "/api/website/storage",
        "headers": [(b"authorization", headers["Authorization"].encode())],
    }
    principal = security.authorize_connection(HTTPConnection(scope))
    assert principal.subject == "jonbranding-web"
    assert [p for p in Permission if has_permission(principal, p)] == [Permission.WEBSITE_STORAGE]
    for variant in [{"method": "GET"}, {"path": "/api/leads"}, {"path": "/api/website/storage/other"},
                    {"path": "/api/tasks"}, {"type": "websocket"}]:
        assert security.authorize_connection(HTTPConnection({**scope, **variant})) is None


def test_authentication_precedes_storage_access(credentials, monkeypatch):
    path, headers = credentials
    run = Mock(return_value={"rows": [{"ok": 1}], "rowsAffected": 0})
    monkeypatch.setattr(website_storage.website_storage, "run", run)
    app = FastAPI()
    app.include_router(website_storage.router)
    with TestClient(app) as http:
        def ping(auth):
            return http.post("/api/website/storage", json={"action": "health.ping", "args": []}, headers=auth)

        assert ping(headers).status_code == 200
        run.assert_called_once_with("health.ping", [])
        run.reset_mock()
        assert ping({"Authorization": "Bearer jbweb_" + secrets.token_urlsafe(48)}).status_code == 401
        assert ping({}).status_code == 401
        path.write_bytes(b"invalid")
        assert ping(headers).status_code == 401
        path.unlink()
        assert ping(headers).status_code == 401
        run.assert_not_called()
