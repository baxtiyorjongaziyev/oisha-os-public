"""Cockpit routes hold client names and revenue: every one needs a login."""
import pytest
from starlette.testclient import TestClient

from src.api.routes.metasell_dashboard import router, webhook_router
from src.api_server import app

PREFIXES = ("", "/api/dashboard", "/api/cockpit")
ROUTES = [
    (method, prefix + route.path)
    for route in router.routes
    for method in route.methods
    for prefix in PREFIXES
]


@pytest.mark.parametrize("method,path", ROUTES)
def test_no_cockpit_route_answers_without_login(method, path):
    response = TestClient(app).request(method, path, json={} if method == "POST" else None)
    assert response.status_code == 401, response.text[:200]


def test_only_phone_webhooks_stay_open():
    assert {r.path for r in webhook_router.routes} == {
        "/telephony/webhook/utel",
        "/telephony/webhook/onlinepbx",
    }


def test_browser_is_sent_to_login_and_back():
    response = TestClient(app).get(
        "/metasell-console", headers={"accept": "text/html"}, follow_redirects=False
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/api/auth/telegram/login?next=/metasell-console"
