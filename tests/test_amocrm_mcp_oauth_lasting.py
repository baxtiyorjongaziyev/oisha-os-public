"""One approval should keep claude.ai connected: refresh races, lost replies,
old tokens and long idle periods must not force a reconnect."""

import json
import time
from urllib.parse import parse_qs, urlsplit

import pytest
from starlette.testclient import TestClient

from src.services.core.amocrm_mcp import oauth as oauth_mod
from src.services.core.amocrm_mcp.oauth import OwnerApprovedOAuth, _key
from src.services.core.amocrm_mcp.server import AmoCRMReadService, build_app
from tests.test_amocrm_mcp_oauth import (
    BASE,
    CALLBACK,
    INIT,
    SECRET,
    FakeClient,
    H,
    _approve_key,
    _authorize,
    _pkce,
    _register,
)


@pytest.fixture
def connected(tmp_path):
    sent = []
    auth = OwnerApprovedOAuth(str(tmp_path / "o.sqlite"), BASE, static_secret=SECRET,
                              notify=lambda text, button, url: sent.append(url) or True)
    app = build_app(SECRET, AmoCRMReadService(FakeClient()), None, oauth=auth)
    with TestClient(app, base_url="https://oisha.jonbranding.uz") as c:
        client_id = _register(c).json()["client_id"]
        verifier, challenge = _pkce()
        r = _authorize(c, client_id, challenge)
        c.post("/oauth/approve", data={"a": _approve_key(sent[0]), "decision": "allow"})
        loc = urlsplit(r.headers["location"])
        w = c.get(loc.path.replace("/amocrm", "", 1) + "?" + loc.query, follow_redirects=False)
        code = parse_qs(urlsplit(w.headers["location"]).query)["code"][0]
        tok = c.post("/token", data={"grant_type": "authorization_code", "code": code,
                                     "redirect_uri": CALLBACK, "client_id": client_id,
                                     "code_verifier": verifier, "resource": BASE + "/mcp"}).json()
        yield c, auth, client_id, tok


def _refresh(c, client_id, refresh, scope=None):
    data = {"grant_type": "refresh_token", "client_id": client_id, "refresh_token": refresh}
    if scope:
        data["scope"] = scope
    return c.post("/token", data=data)


def _works(c, access):
    return c.post("/mcp", json=INIT, headers={**H, "authorization": f"Bearer {access}"}).status_code == 200


def test_two_refreshes_at_once_both_succeed(connected):
    c, _, client_id, tok = connected
    a = _refresh(c, client_id, tok["refresh_token"])
    b = _refresh(c, client_id, tok["refresh_token"])
    assert a.status_code == 200 and b.status_code == 200
    # Whichever answer the client kept, it keeps working.
    for answer in (a.json(), b.json()):
        assert _works(c, answer["access_token"])
    assert _refresh(c, client_id, a.json()["refresh_token"]).status_code == 200


def test_reply_lost_in_restart_then_retry_with_old_token(connected):
    c, _, client_id, tok = connected
    lost = _refresh(c, client_id, tok["refresh_token"]).json()  # client never saw this
    retry = _refresh(c, client_id, tok["refresh_token"])
    assert retry.status_code == 200
    newest = _refresh(c, client_id, retry.json()["refresh_token"])
    assert newest.status_code == 200
    # Once a newer token is used, the older ones are done.
    assert _refresh(c, client_id, tok["refresh_token"]).status_code == 400
    assert _refresh(c, client_id, lost["refresh_token"]).status_code == 400
    assert _refresh(c, client_id, newest.json()["refresh_token"]).status_code == 200


def test_reusing_one_token_keeps_the_chain_bounded(connected):
    c, auth, client_id, tok = connected
    last = None
    for _ in range(8):
        last = _refresh(c, client_id, tok["refresh_token"])
        assert last.status_code == 200
    with auth.db() as conn:
        rows = conn.execute("SELECT COUNT(*) FROM oauth WHERE kind='refresh'").fetchone()[0]
    assert rows <= oauth_mod.REFRESH_KEEP
    assert _refresh(c, client_id, last.json()["refresh_token"]).status_code == 200


def test_refresh_scope_with_offline_access_always_accepted(connected):
    c, _, client_id, tok = connected  # authorize sent no scope at all
    for scope in ("amocrm offline_access", "amocrm", "offline_access"):
        r = _refresh(c, client_id, tok["refresh_token"], scope)
        assert r.status_code == 200, (scope, r.text)
        assert _works(c, r.json()["access_token"])
        tok = r.json()
    assert _refresh(c, client_id, tok["refresh_token"], "telegram").status_code == 400


def test_tokens_from_before_this_change_still_refresh(connected):
    c, auth, client_id, tok = connected
    subject_row = None
    with auth.db() as conn:  # make the grant and refresh row look like the old format
        for kind, key, value in conn.execute("SELECT kind, key, value FROM oauth").fetchall():
            data = json.loads(value)
            if kind == "grant":
                data.pop("chain")
                subject_row = key
            elif kind == "refresh":
                data["scopes"] = ["amocrm"]
            else:
                continue
            conn.execute("UPDATE oauth SET value=? WHERE kind=? AND key=?", (json.dumps(data), kind, key))
    assert subject_row
    r = _refresh(c, client_id, tok["refresh_token"], "amocrm offline_access")
    assert r.status_code == 200 and _works(c, r.json()["access_token"])
    assert _refresh(c, client_id, r.json()["refresh_token"]).status_code == 200


def test_each_refresh_pushes_every_expiry_forward(connected):
    c, auth, client_id, tok = connected
    soon = int(time.time()) + 60
    with auth.db() as conn:
        conn.execute("UPDATE oauth SET expires=? WHERE kind IN ('grant','refresh','client')", (soon,))
    r = _refresh(c, client_id, tok["refresh_token"])
    assert r.status_code == 200
    year = int(time.time()) + 300 * 86400
    with auth.db() as conn:
        for kind in ("grant", "client"):
            assert conn.execute("SELECT MIN(expires) FROM oauth WHERE kind=?", (kind,)).fetchone()[0] > year
        new_key = _key(auth.salt, r.json()["refresh_token"])
        assert conn.execute("SELECT expires FROM oauth WHERE kind='refresh' AND key=?",
                            (new_key,)).fetchone()[0] > year
    assert r.json()["expires_in"] == oauth_mod.ACCESS_TTL


def test_revoke_all_still_ends_everything(connected):
    c, auth, client_id, tok = connected
    r = _refresh(c, client_id, tok["refresh_token"]).json()
    auth.revoke_all()
    assert not _works(c, r["access_token"])
    assert _refresh(c, client_id, r["refresh_token"]).status_code == 400
    assert _refresh(c, client_id, tok["refresh_token"]).status_code == 400


def test_kept_refresh_token_gets_its_own_expiry_renewed(connected):
    c, auth, client_id, tok = connected
    key = _key(auth.salt, tok["refresh_token"])
    with auth.db() as conn:  # an old token close to its embedded deadline
        value = json.loads(conn.execute("SELECT value FROM oauth WHERE kind='refresh' AND key=?",
                                        (key,)).fetchone()[0])
        value["expires_at"] = int(time.time()) + 60
        conn.execute("UPDATE oauth SET value=? WHERE kind='refresh' AND key=?", (json.dumps(value), key))
    assert _refresh(c, client_id, tok["refresh_token"]).status_code == 200
    with auth.db() as conn:
        row = conn.execute("SELECT value, expires FROM oauth WHERE kind='refresh' AND key=?",
                           (_key(auth.salt, tok["refresh_token"]),)).fetchone()
    year = int(time.time()) + 300 * 86400
    # The SDK checks the embedded expires_at, so it must slide with the row.
    assert json.loads(row[0])["expires_at"] > year and row[1] > year


def test_refresh_holds_the_write_lock_against_revoke(connected, monkeypatch):
    import sqlite3

    c, auth, client_id, tok = connected
    blocked, grant_reads = [], []
    real_read = auth.read

    def read(kind, key, **kw):
        if kind == "grant":
            grant_reads.append(key)
        # 1st grant read: load_refresh_token (no lock needed); 2nd: inside the exchange.
        if kind == "grant" and len(grant_reads) == 2:
            other = sqlite3.connect(auth.path, timeout=0.1)
            try:
                other.execute("DELETE FROM oauth WHERE kind='grant'")
                other.commit()
                blocked.append(False)
            except sqlite3.OperationalError:
                blocked.append(True)
            finally:
                other.close()
        return real_read(kind, key, **kw)

    monkeypatch.setattr(auth, "read", read)
    assert _refresh(c, client_id, tok["refresh_token"]).status_code == 200
    assert blocked == [True]
