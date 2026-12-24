"""Synthetic daily review tests. Do not start agy or query live Oisha here."""

import json
import stat
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from scripts.prod import oisha_antigravity_review as review


def test_readiness_only_exposes_boolean_contract():
    body = {
        "ready": True,
        "status": "degraded",
        "blocking": [],
        "degraded": ["crm_reads_blocked"],
        "checks": {"detail": "synthetic, must never be sent"},
    }
    with patch("http.client.HTTPConnection") as connect:
        response = connect.return_value.getresponse.return_value
        response.status = 200
        response.read.return_value = json.dumps(body).encode()
        assert review.readiness() == {"ready": True, "degraded": True}
        connect.assert_called_once_with("127.0.0.1", 8080, timeout=5)
        connect.return_value.request.assert_called_once_with("GET", "/readyz/")
        body["ready"] = "true"
        response.read.return_value = json.dumps(body).encode()
        assert review.readiness() == {}
        response.status = 302
        assert review.readiness() == {}
        response.status = 503
        response.read.return_value = b"synthetic invalid"
        assert review.readiness() == {}



@pytest.mark.parametrize("code, status", [
    (1, "Signed out"),
    (0, "Unknown plan"),
    (0, "Google Workspace pay-as-you-go"),
    (0, "Personal account using Google Cloud project"),
])
def test_unverified_plan_never_runs_agent(tmp_path, code, status):
    response = subprocess.CompletedProcess([], code, stdout=status.encode())
    with patch("subprocess.run", return_value=response) as run, patch.object(
        review, "ATTESTATION", tmp_path / "absent"
    ):
        assert review.daily_review(tmp_path) == "skip_unverified_login"
    assert run.call_count == 1
    assert run.call_args.args[0] == ["/opt/oisha-agy/bin/agy", "login", "--status"]
    assert not list(tmp_path.glob("*.json"))


def test_only_once_with_subscription_tools_blocked_and_local_report(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "synthetic")
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", "synthetic")
    login = subprocess.CompletedProcess([], 0, stdout=b"Plan: Google AI Pro")
    result = {"response": "Synthetic summary", "status": "SUCCESS", "trace": "private"}
    metrics = {"ready": True, "degraded": False}
    answer = subprocess.CompletedProcess([], 0, stdout=json.dumps(result).encode())
    reports = tmp_path / "reports"
    with patch("subprocess.run", side_effect=[login, answer]) as run, patch.object(
        review, "readiness", return_value=metrics,
    ):
        assert review.daily_review(reports) == "saved"
        assert review.daily_review(reports) == "already_attempted"
    assert run.call_count == 2
    for call in run.call_args_list:
        assert "synthetic" not in call.kwargs["env"].values()
        assert call.kwargs["stdin"] == subprocess.DEVNULL
    command = run.call_args.args[0]
    assert command[0] == "/opt/oisha-agy/bin/agy"
    assert {"-p", "--sandbox", "--disable-slash-commands"} <= set(command)
    settings = json.loads(command[command.index("--settings") + 1])
    assert settings["useG1Credits"] is False
    assert settings["modelProvider"] == ""
    assert settings["toolPermission"] == "strict"
    assert set(settings["permissions"]["deny"]) == {
        "command(*)", "read_file(*)", "write_file(*)", "mcp(*)", "read_url(*)", "execute_url(*)",
    }
    report, = reports.glob("*.json")
    saved = json.loads(report.read_text("utf-8"))
    assert saved["metrics"] == metrics
    assert saved["review"] == "Synthetic summary"
    assert "private" not in str(saved)


@pytest.mark.parametrize("mode, uid, plan, expected", [
    (0o644, 0, "Signed in", True),
    (0o664, 0, "Signed in", False),
    (0o644, 1550, "Signed in", False),
    (0o644, 0, "Google Workspace pay-as-you-go", False),
    (0o644, 0, "Google Cloud", False),
])
def test_attestation_only_confirms_ambiguous_login(mode, uid, plan, expected):
    marker = Mock()
    marker.lstat.return_value = SimpleNamespace(
        st_mode=stat.S_IFREG | mode, st_uid=uid, st_size=9,
    )
    marker.read_bytes.return_value = b"personal\n"
    reply = subprocess.CompletedProcess([], 0, stdout=plan.encode())
    with patch.object(review, "ATTESTATION", marker), patch("subprocess.run", return_value=reply):
        assert review.personal_login() is expected


@pytest.mark.parametrize("code, stdout", [
    (1, b"quota exceeded"),
    (0, b'{"status":"FAILED","response":"synthetic"}'),
    (0, b'{"status":"SUCCESS","response":"  "}'),
    (0, b'{"status":"SUCCESS","response":"' + b"x" * 2001 + b'"}'),
    (0, b"malformed"),
])
def test_failed_review_never_retries_or_saves_generated_content(tmp_path, code, stdout):
    old = tmp_path / "2000-01-01.json"
    old.touch()
    keep = tmp_path / "unrelated.txt"
    keep.touch()
    failed = subprocess.CompletedProcess([], code, stdout=stdout)
    with patch.object(review, "personal_login", return_value=True), patch.object(
        review, "readiness", return_value={"ready": True, "degraded": True},
    ), patch("subprocess.run", return_value=failed) as run:
        assert review.daily_review(tmp_path) == "review_unavailable"
        assert review.daily_review(tmp_path) == "already_attempted"
    assert run.call_count == 1
    assert not list(tmp_path.glob("*.json"))
    assert keep.exists()


