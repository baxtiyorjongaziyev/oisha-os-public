"""Cockpit routes hold client names and revenue: every one needs a login."""
import pytest
from starlette.testclient import TestClient

from src.api.auth_service import issue_session_jwt
from src.api.crm_navigation import BOARD, CONSOLE, otp_destination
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


@pytest.mark.parametrize(
    "role,allowed",
    [("owner", True), ("admin", True), ("targetolog", True), ("seller", False), ("viewer", False)],
)
def test_only_roles_that_see_all_leads_get_in(monkeypatch, role, allowed):
    secret = "j" * 40
    monkeypatch.setenv("JWT_SECRET", secret)
    token = issue_session_jwt(
        user_id=1111001, username="synthetic", first_name="Synthetic", role=role, secret=secret
    )
    client = TestClient(app, cookies={"oisha_token": token})
    for path in ("/metasell-console", "/api/dashboard/quiz/questions"):
        status = client.get(path).status_code
        assert (status == 200) is allowed, (role, path, status)
        assert allowed or status in (401, 403), (role, path, status)
    assert otp_destination(CONSOLE, role) == (CONSOLE if allowed else None)


def test_seller_code_still_opens_the_board():
    assert otp_destination(BOARD, "seller") == BOARD
    assert otp_destination(BOARD, "viewer") is None
