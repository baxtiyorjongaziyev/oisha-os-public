"""Synthetic, temporary website database. No traffic or genuine credentials."""
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest

from src import local_storage
from src.services.core.website_storage import run

_NOW = "2026-12-20T09:15:01.123Z"
_LATER = "2026-12-20T09:16:01.123Z"
_SCHEMA = """
CREATE TABLE affiliates (
 id TEXT PRIMARY KEY, full_name TEXT, phone TEXT UNIQUE, telegram_username TEXT,
 promo_code TEXT UNIQUE, access_token TEXT UNIQUE, created_at TEXT);
CREATE TABLE referrals (
 id TEXT PRIMARY KEY, affiliate_id TEXT REFERENCES affiliates(id), amocrm_lead_id INTEGER,
 lead_name TEXT, lead_phone TEXT NOT NULL, service_hint TEXT, status TEXT, created_at TEXT, won_at TEXT);
CREATE TABLE payouts (
 id TEXT PRIMARY KEY, referral_id TEXT UNIQUE REFERENCES referrals(id),
 affiliate_id TEXT REFERENCES affiliates(id), service TEXT, amount INTEGER, paid INTEGER, paid_at TEXT,
 created_at TEXT);
CREATE TABLE failed_leads (
 event_id TEXT PRIMARY KEY, lead_data TEXT, status TEXT, integration TEXT, error_message TEXT,
 error_status INTEGER, error_detail TEXT, error_type TEXT, retry_count INTEGER DEFAULT 0,
 amocrm_lead_id INTEGER, created_at TEXT, updated_at TEXT, retried_at TEXT);
CREATE TABLE rate_limits (key TEXT PRIMARY KEY, count INTEGER, reset_at INTEGER, updated_at TEXT);
CREATE TABLE oauth_tokens (
 service_name TEXT PRIMARY KEY, access_token TEXT, refresh_token TEXT, expires_at TEXT,
 updated_at TEXT, extra_data TEXT);
INSERT INTO oauth_tokens(service_name,access_token) VALUES ('amocrm','unrelated'),('userbot_session','unrelated');
"""


@pytest.fixture
def site(tmp_path, monkeypatch):
    path = tmp_path / "synthetic.sqlite"
    with closing(sqlite3.connect(path)) as db:
        db.executescript(_SCHEMA)
    monkeypatch.setattr(local_storage, "shared_path", lambda: path)
    return path


def test_affiliates_and_referrals(site):
    assert run("health.ping", []) == {"rows": [{"ok": 1, "pending": 0, "newest": None}], "rowsAffected": 0}
    run("affiliate.create", ["a", "Example", "example", None, "PROMO", "synthetic", _NOW])
    for name, value in (("byPromo", "PROMO"), ("byToken", "synthetic"), ("byPhone", "example")):
        assert run("affiliate." + name, [value])["rows"][0]["id"] == "a"
    assert run("affiliate.promoExists", ["PROMO"])["rows"] == [{"id": "a"}]
    assert not run("affiliate.byPromo", ["' OR 1=1 --"])["rows"]
    run("referral.create", ["r", "a", 41, "Sample", "", None, _NOW])
    assert run("referral.byLead", [41])["rows"][0]["status"] == "new"
    run("referral.lost", ["r"])
    assert run("referral.byAffiliate", ["a"])["rows"][0]["status"] == "lost"
    run("referral.won", [_NOW, "r"])
    assert run("referral.byLead", [41])["rows"][0]["won_at"] == _NOW
    assert run("admin.referrals", [])["rows"] == [{"affiliate_id": "a"}]
    assert "access_token" not in run("admin.affiliates", [])["rows"][0]


def test_payout_requires_matching_referral_and_exact_amount(site):
    for affiliate in ("a", "b"):
        run("affiliate.create", [affiliate, "Test", affiliate, None, affiliate, affiliate, _NOW])
    run("referral.create", ["r", "a", None, "Sample", "example", "logo", _NOW])
    for affiliate, amount in (("b", 500_000), ("a", 0), ("a", 1_200_000)):
        with pytest.raises(ValueError):
            run("payout.create", ["p", "r", affiliate, "logo", amount, _NOW])
    assert not run("payout.byReferral", ["r"])["rows"]
    assert run("referral.byAffiliate", ["a"])["rows"][0]["status"] == "new"
    payment = ["p", "r", "a", "logo", 500_000, _NOW]
    run("payout.create", payment)
    assert run("referral.byAffiliate", ["a"])["rows"][0]["status"] == "won"
    assert run("payout.byAffiliate", ["a"])["rows"][0]["id"] == "p"
    assert run("admin.payouts", [])["rows"] == [{"affiliate_id": "a", "amount": 500_000}]
    assert run("payout.list", ["unpaid"])["rows"][0]["lead_name"] == "Sample"
    assert run("payout.markPaid", [_NOW, "p"])["rowsAffected"] == 1
    assert run("payout.markPaid", [_LATER, "p"])["rowsAffected"] == 0
    with pytest.raises(ValueError):
        run("payout.create", payment)
    assert not run("payout.list", ["unpaid"])["rows"]
    assert run("payout.list", ["paid"])["rows"] == run("payout.list", ["all"])["rows"]
    assert run("payout.byReferral", ["r"])["rows"][0]["paid_at"] == _NOW


def test_pending_batch_has_one_consumer_and_sent_stays_sent(site):
    params = ["example", "{}", "synthetic error", None, None, None, _NOW, _NOW]
    run("failed.enqueue", params)
    assert run("health.ping", [])["rows"] == [{"ok": 1, "pending": 1, "newest": _NOW}]
    with ThreadPoolExecutor(max_workers=2) as pool:
        claims = list(pool.map(lambda _: run("failed.pending", [1]), range(2)))
    assert sum(len(c["rows"]) for c in claims) == 1
    assert run("failed.enqueue", params)["rowsAffected"] == 0
    assert run("failed.retry", [1, "synthetic", _NOW, "example"])["rowsAffected"] == 1
    assert run("failed.pending", [25])["rows"][0]["retry_count"] == 1
    assert run("failed.retry", [1, "synthetic", _NOW, "example"])["rowsAffected"] == 0
    assert run("failed.sent", [42, _NOW, _NOW, "example"])["rowsAffected"] == 1
    assert run("failed.enqueue", params)["rowsAffected"] == 0
    assert run("failed.retry", [2, "synthetic", _NOW, "example"])["rowsAffected"] == 0
    assert run("failed.pending", [1])["rows"] == []


def test_rate_hits_and_reset(site):
    for now, reset, expected in ((10, 20, 1), (15, 25, 2), (20, 30, 1)):
        result = run("rate.hit", ["a" * 64, reset, now, now, reset])
        assert result["rows"] == [{"count": expected, "reset_at": 20 if now < 20 else 30}]


def test_website_identity_cannot_access_other_credentials(site):
    assert not run("oauth.websiteRead", [])["rows"]
    assert not run("oauth.instagramRead", [])["rows"]
    for key in ("amocrm", "userbot_session", "instagram"):
        with pytest.raises(ValueError):
            run("oauth.websiteWrite", [key, "example", "", _NOW, _NOW, "{}"])
    run("oauth.websiteWrite", ["website_tokens", "first", "", _LATER, _LATER, "{}"])
    run("oauth.websiteWrite", ["website_tokens", "stale", "", _NOW, _NOW, "{}"])
    run("oauth.instagramWrite", ["second", _NOW, _NOW, "{}"])
    assert run("oauth.websiteRead", [])["rows"][0]["access_token"] == "first"
    assert run("oauth.instagramRead", [])["rows"][0]["access_token"] == "second"
    with closing(sqlite3.connect(site)) as db:
        assert db.execute("SELECT COUNT(*) FROM oauth_tokens WHERE access_token='unrelated'").fetchone() == (2,)


@pytest.mark.parametrize("action,args", [
    ("SELECT 1", []), ("health.ping", [1]), ([], []), ("payout.list", ["other"]),
    ("failed.pending", [True]), ("failed.pending", [-1]), ("failed.pending", [26]),
    ("affiliate.byToken", ["x" * 513]), ("oauth.websiteRead", ["amocrm"]),
    ("rate.hit", ["key", 10, 5, 5, 10]), ("failed.pending", {"limit": 1}),
])
def test_malformed_actions_rejected_before_open(action, args, monkeypatch):
    monkeypatch.setattr(local_storage, "shared_path", lambda: pytest.fail("unexpected DB access"))
    with pytest.raises(ValueError):
        run(action, args)


def test_no_creation_or_remote_fallback(monkeypatch, tmp_path):
    missing = tmp_path / "missing.sqlite"
    for path in (None, missing):
        monkeypatch.setattr(local_storage, "shared_path", lambda: path)
        with pytest.raises(RuntimeError):
            run("health.ping", [])
    assert not missing.exists()
