import struct
import sys
from types import SimpleNamespace

import pytest

from deploy.fleet import bridge, dashboard, report


def test_domain_routing_and_evidence():
    path, data = bridge.route("mrjon", ["handoff", "training", "request-1", "Synthetic"])
    assert path == "/api/tasks" and data["owner"] == "amina"
    assert data["idempotency_key"] == "mrjon:training:request-1"
    assert bridge.route("amina", ["inbox"]) == ("/api/tasks?owner=amina&status=active&limit=50&offset=0", None)
    assert bridge.route("amina", ["inbox", "2"])[0].endswith("&offset=50")
    assert bridge.route("oisha", ["lessons"]) == ("/api/lessons", None)
    assert bridge.route("amina", ["complete", "1" * 32, "source"])[1]["evidence"]


@pytest.mark.parametrize("args", [["status", "../crm"], ["claim", "a" * 32, "other"],
                                  ["handoff", "invalid", "id", "title"], ["send_message"]])
def test_no_arbitrary_operations(args):
    with pytest.raises((ValueError, StopIteration)):
        bridge.route("amina", args)


def test_monitor_distinguishes_no_data():
    assert report.counts(["HTTP 429 rate limit", "ok"])["rate_limit_lines"] == 1
    html = dashboard.render({"as_of": "2026-01-01T00:00:00+00:00", "bots": {}})
    assert "05:00" in html and "—" in html and "MiB" in html


@pytest.mark.parametrize("unit,uid,role", [
    ("openclaw-gateway", 2, "mrjon"), ("hermes-gateway", 3, "amina"), ("oisha", 1, "oisha"),
    ("openclaw-gateway", 1, None), ("oisha", 2, None), ("hermes-gateway", 2, None), ("other", 2, None),
])
def test_role_needs_both_the_unit_and_its_user(monkeypatch, unit, uid, role):
    uids = {"deploy": 1, "mrjon": 2, "hermes": 3}
    monkeypatch.setitem(sys.modules, "pwd", SimpleNamespace(getpwnam=lambda n: SimpleNamespace(pw_uid=uids[n])))
    monkeypatch.setattr(bridge.socket, "SO_PEERCRED", 17, raising=False)
    monkeypatch.setattr(bridge.Path, "read_text", lambda self: f"0::/system.slice/{unit}.service\n")
    peer = SimpleNamespace(getsockopt=lambda *a: struct.pack("3i", 99, uid, uid))
    if role:
        assert bridge.identity(peer) == role
    else:
        with pytest.raises((PermissionError, KeyError)):
            bridge.identity(peer)
