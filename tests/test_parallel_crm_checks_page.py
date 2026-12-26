"""The seller board and the manager checks page share one template."""
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api import security
from src.api.crm import menu as crm_menu
from src.api.auth_service import SELLER_PATH_PREFIXES
from src.api.crm.navigation import CHECKS, CRM_PAGES
from src.api.rbac import Principal, Role
from src.api.routes import chat_manager
from src.api.crm.routes import parallel_crm, seller_panel
from src.services.api_server.oauth import _ALLOWED_REDIRECTS
from src.services.core.crm.parallel import runtime

BASE = "/api/crm/parallel"
CHECK_IDS = ("sales-report", "overlap-review", "intake-links", "intake-review",
             "task-links", "meta-deliveries", "meta-receipts")


@pytest.fixture
def browser(monkeypatch):
    who = [Principal("synthetic", Role.OWNER, "session")]
    monkeypatch.setattr(security, "authorize_connection", lambda request: who[0])
    monkeypatch.setattr(runtime, "get_store", AsyncMock(side_effect=AssertionError("no store")))
    app = FastAPI()
    app.include_router(parallel_crm.router)
    return TestClient(app), who


def _checks_block(html):
    start = html.index('<section class="checks"')
    return html[start:html.index("</section>\n    <section id=\"task-review\"", start)]


def test_board_hides_checks_and_checks_page_hides_board(browser):
    client, _ = browser
    board = client.get(BASE + "/console")
    assert board.status_code == 200
    assert '<body data-view="board">' in board.text
    assert '<h1>Sotuv doskasi</h1>' in board.text
    block = _checks_block(board.text)
    for element in CHECK_IDS:
        assert f'id="{element}"' in block
    for element in ("board", "prev", "add-lead", "intake", "detail", "operations"):
        assert f'id="{element}"' in board.text

    checks = client.get(BASE + "/checks")
    assert checks.status_code == 200
    assert '<body data-view="checks">' in checks.text
    assert "<h1>Tekshiruvlar</h1>" in checks.text and "<h1>Sotuv doskasi</h1>" not in checks.text
    assert 'aria-current="page" href="/api/crm/parallel/checks"' in checks.text
    assert checks.headers["content-security-policy"].startswith("default-src 'self'")

    css = client.get(BASE + "/assets/parallel_crm.css").text
    assert 'body[data-view="board"] .checks{display:none}' in css
    assert 'body[data-view="checks"] .board-only{display:none}' in css


def test_only_managers_get_the_checks_page_and_link(browser):
    client, who = browser
    assert 'href="/api/crm/parallel/checks"' in client.get(BASE + "/console").text
    who[0] = Principal("admin", Role.ADMIN, "session")
    assert client.get(BASE + "/checks").status_code == 200
    for role in (Role.SELLER, Role.TARGETOLOG):
        who[0] = Principal("other", role, "session")
        assert client.get(BASE + "/checks").status_code == 403
        board = client.get(BASE + "/console")
        assert board.status_code == 200
        assert 'href="/api/crm/parallel/checks"' not in board.text


def test_checks_page_survives_login_redirect():
    assert CRM_PAGES[CHECKS] == CHECKS
    assert CHECKS in _ALLOWED_REDIRECTS


CHAT_PAGES = ("/api/chat/", "/api/chat/zayavkalar", "/api/chat/analitika", "/api/chat/sozlamalar")
PANEL = "/api/seller-panel/"


def _hrefs(client):
    html = client.get(BASE + "/console").text
    assert "<!-- module-links -->" not in html
    return {path for path in (*CHAT_PAGES, PANEL) if f'href="{path}"' in html}, html


def test_menu_links_follow_role_and_session(browser):
    client, who = browser
    for role in (Role.OWNER, Role.ADMIN):
        who[0] = Principal("synthetic", role, "session")
        links, html = _hrefs(client)
        assert links == {*CHAT_PAGES, PANEL} and "Koʻproq" in html
    # Real seller sessions always carry this path limit.
    who[0] = Principal("synthetic", Role.SELLER, "session", path_prefix=SELLER_PATH_PREFIXES)
    links, html = _hrefs(client)
    assert links == {PANEL} and "Koʻproq" not in html
    for principal in (Principal("synthetic", Role.TARGETOLOG, "session"),
                      Principal("synthetic", Role.OWNER, "service_token"),
                      Principal("synthetic", Role.OWNER, "session", path_prefix=BASE)):
        who[0] = principal
        assert _hrefs(client)[0] == set()


def test_menu_links_point_to_existing_pages():
    pages = {route.path for router in (chat_manager.router, seller_panel.router) for route in router.routes}
    owner = Principal("synthetic", Role.OWNER, "session")
    assert {url for _, url, _ in crm_menu.module_links(owner)} <= pages
