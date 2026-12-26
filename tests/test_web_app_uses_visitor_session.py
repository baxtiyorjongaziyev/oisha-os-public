"""apps/web once attached the master key to anonymous requests. Keep that from returning."""
from pathlib import Path

from src.api.crm.navigation import WEB_PAGES, otp_destination
from src.services.api_server.oauth import _safe_login_next

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "apps" / "web" / "src"


def test_web_app_never_reads_a_server_key():
    for path in [*WEB.rglob("*.ts"), *WEB.rglob("*.tsx")]:
        text = path.read_text(encoding="utf-8")
        assert "OISHA_API_SECRET" not in text and "SERVER_API_KEY" not in text, path
    unit = (ROOT / "deploy" / "oisha-web.service").read_text(encoding="utf-8")
    assert "UnsetEnvironment=OISHA_API_SECRET NEXT_SERVER_API_KEY" in unit


def test_every_web_page_is_a_login_destination():
    sections = {p.name for p in (WEB / "app" / "(dashboard)").iterdir() if p.is_dir()} | {"chat"}
    assert sections == {page.split("/")[1] for page in WEB_PAGES}
    for page in WEB_PAGES:
        assert _safe_login_next(page) == page
        assert otp_destination(page, "admin") == page
        assert otp_destination(page, "seller") is None
