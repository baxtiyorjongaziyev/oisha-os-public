"""Workflow rules for a public repository.

Jobs that touch the production server live in the private control repository. These checks
catch mistakes in our own workflows. They cannot stop a fork from editing a workflow inside
its own pull request, which is why the production runner is never registered here.
"""
import re
from pathlib import Path

import yaml

WORKFLOWS = sorted((Path(__file__).resolve().parents[1] / ".github" / "workflows").glob("*.yml"))
# The private control repository deploys a main commit only after these succeeded on its push.
DEPLOY_GATE = ("test.yml", "gitleaks.yml", "personal-data-guard.yml")
SERVER_SECRET = re.compile(r"secrets\.(?:HETZNER|ORACLE|BOT_TOKEN|AMOCRM|META|INSTAGRAM|TELEGRAM|TG_|API_ID|API_HASH)")


def load():
    for path in WORKFLOWS:
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        on = doc.get(True, doc.get("on")) or {}
        yield path.name, on if isinstance(on, dict) else {on: None}, doc["jobs"]


def self_hosted(job):
    return "uses" not in job and not str(job.get("runs-on")).startswith(("ubuntu-", "windows-", "macos-"))


def test_no_job_uses_a_self_hosted_runner():
    bad = [(n, j) for n, _, jobs in load() for j, job in jobs.items() if self_hosted(job)]
    assert not bad, bad


def test_no_workflow_reads_server_or_client_system_secrets():
    bad = [p.name for p in WORKFLOWS if SERVER_SECRET.search(p.read_text(encoding="utf-8"))]
    assert not bad, bad


def test_pull_request_target_is_not_used():
    assert not [n for n, on, _ in load() if "pull_request_target" in on]


def test_deploy_gate_runs_on_every_push_to_main():
    events = {n: on for n, on, _ in load()}
    for name in DEPLOY_GATE:
        push = events[name]["push"]
        assert "main" in push["branches"], name
        assert not {"paths", "paths-ignore"} & set(push), name


def test_personal_data_guard_covers_every_pull_request():
    assert "pull_request" in {n: on for n, on, _ in load()}["personal-data-guard.yml"]
