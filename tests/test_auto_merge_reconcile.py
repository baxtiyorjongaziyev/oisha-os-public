"""Execute the real workflow shell against synthetic GitHub state, never GitHub."""
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest
import yaml


# Windows jq emits CRLF unless binary mode is selected for Git Bash.
_JQ_MODE = 'jq() { command jq -b "$@"; }\n' if os.name == "nt" else ""


def _add_jq(env):
    if os.name != "nt" or shutil.which("jq"):
        return
    packages = Path(os.environ["LOCALAPPDATA"]) / "Microsoft/WinGet/Packages"
    for exe in [ROOT / ".review-tools/jq.exe", *packages.glob("jqlang.jq_*/jq.exe")]:
        if exe.is_file():
            env["PATH"] = str(exe.parent) + os.pathsep + env["PATH"]
            return


ROOT = Path(__file__).resolve().parents[1]


SHA = "synthetic-head"
REQUIRED = ("test.yml", "gitleaks.yml", "hetzner-deploy.yml")


def _workflow():
    return yaml.safe_load((ROOT / ".github/workflows/auto-merge.yml").read_text(encoding="utf-8"))


def _run(name, conclusion="success", status="completed", run_id=1):
    return {"id": run_id, "path": f".github/workflows/{name}", "status": status, "conclusion": conclusion}


GREEN = [_run(name) for name in REQUIRED]


def _execute(tmp_path, *, updates=None, runs=None, pulls=None, token="synthetic-pat", merge_exit="0",
             later_runs=None):
    bash = "C:/Program Files/Git/bin/bash.exe" if os.name == "nt" else shutil.which("bash")
    assert bash, "bash is required to verify the workflow shell"
    state = dict(state="OPEN", isDraft=False, isCrossRepository=False, labels=[],
                 headRefOid=SHA, mergeable="MERGEABLE", author={"login": "synthetic-owner"})
    state.update(updates or {})
    if pulls is None:
        pulls = [{"number": 1190, "state": "open", "base": {"ref": "main"}, "head": {"sha": SHA}}]
    (tmp_path / "state.json").write_text(json.dumps(state))
    (tmp_path / "pulls.json").write_text(json.dumps(pulls))
    (tmp_path / "runs.json").write_text(json.dumps({"workflow_runs": GREEN if runs is None else runs}))
    if later_runs is not None:
        (tmp_path / "later.json").write_text(json.dumps({"workflow_runs": later_runs}))
    prelude = """
    sleep() { if [[ -f later.json ]]; then cp later.json runs.json; fi; }
    gh() {
      case "$1 $2" in
        "api "*/pulls) cat pulls.json ;;
        "api "*/actions/runs*) cat runs.json ;;
        "pr view") cat state.json ;;
        *) echo "$GH_TOKEN $*" >> actions.txt; return "$MERGE_EXIT" ;;
      esac
    }
    """
    script = _workflow()["jobs"]["merge-when-green"]["steps"][0]["run"]
    (tmp_path / "run.sh").write_text(_JQ_MODE + prelude + script, encoding="utf-8", newline="\n")
    env = dict(os.environ, HEAD_SHA=SHA, REPO="synthetic/repo", GH_TOKEN="synthetic-read",
               MERGE_TOKEN=token, MERGE_EXIT=merge_exit, MAX_ATTEMPTS="2", WAIT_SECONDS="0")
    _add_jq(env)
    result = subprocess.run([bash, "run.sh"], cwd=tmp_path, env=env,
                            capture_output=True, text=True, timeout=15)
    actions = tmp_path / "actions.txt"
    return result, actions.read_text() if actions.exists() else ""


def test_merges_exact_head_with_pat_when_everything_is_green(tmp_path):
    result, actions = _execute(tmp_path)
    assert result.returncode == 0, result.stderr
    assert actions.strip() == ("synthetic-pat pr merge 1190 --squash --repo synthetic/repo "
                               f"--match-head-commit {SHA}")


@pytest.mark.parametrize("name", REQUIRED)
@pytest.mark.parametrize("status,conclusion", [
    ("in_progress", None), ("queued", None), ("completed", "failure"),
    ("completed", "cancelled"), ("completed", "skipped"), (None, None),
])
def test_waits_until_each_required_workflow_succeeds(tmp_path, name, status, conclusion):
    runs = [run for run in GREEN if not run["path"].endswith("/" + name)]
    if status:
        runs.append(_run(name, conclusion, status))
    result, actions = _execute(tmp_path, runs=runs)
    assert result.returncode == 0, result.stderr
    assert actions == ""
    assert "Not merging" in result.stdout and name in result.stdout


@pytest.mark.parametrize("conclusion,merged", [("success", True), ("failure", False)])
def test_waits_for_a_workflow_that_finishes_after_ci(tmp_path, conclusion, merged):
    others = [_run("test.yml"), _run("gitleaks.yml")]
    result, actions = _execute(tmp_path, runs=others + [_run("hetzner-deploy.yml", None, "in_progress")],
                               later_runs=others + [_run("hetzner-deploy.yml", conclusion)])
    assert result.returncode == 0, result.stderr
    assert ("pr merge 1190" in actions) == merged


def test_newest_run_of_a_workflow_decides(tmp_path):
    result, actions = _execute(tmp_path, runs=GREEN + [_run("test.yml", None, "in_progress", run_id=2)])
    assert (result.returncode, actions) == (0, "")


@pytest.mark.parametrize("updates", [
    {"isDraft": True}, {"isCrossRepository": True}, {"state": "MERGED"},
    {"labels": [{"name": "no-automerge"}]}, {"headRefOid": "newer-head"}, {"mergeable": "CONFLICTING"},
    {"author": {"login": "app/dependabot"}},
])
def test_ineligible_pr_is_never_merged(tmp_path, updates):
    result, actions = _execute(tmp_path, updates=updates)
    assert (result.returncode, actions) == (0, ""), result.stderr


@pytest.mark.parametrize("pull", [
    None,
    {"number": 1, "state": "closed", "base": {"ref": "main"}, "head": {"sha": SHA}},
    {"number": 1, "state": "open", "base": {"ref": "develop"}, "head": {"sha": SHA}},
    {"number": 1, "state": "open", "base": {"ref": "main"}, "head": {"sha": "other"}},
])
def test_no_matching_open_pr_does_nothing(tmp_path, pull):
    result, actions = _execute(tmp_path, pulls=[pull] if pull else [])
    assert (result.returncode, actions) == (0, ""), result.stderr


def test_missing_pat_and_failed_merge_are_errors(tmp_path):
    result, actions = _execute(tmp_path, token="")
    assert result.returncode != 0 and actions == ""
    result, _ = _execute(tmp_path, merge_exit="1")
    assert result.returncode != 0


def test_workflow_contract():
    workflow = _workflow()
    # PyYAML parses the bare key "on" as True.
    assert set(workflow[True]) == {"workflow_run", "pull_request"}
    ci = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text(encoding="utf-8"))
    assert workflow[True]["workflow_run"]["workflows"] == [ci["name"]]
    assert all((ROOT / ".github/workflows" / name).is_file() for name in REQUIRED)
    job = workflow["jobs"]["merge-when-green"]
    assert "workflow_run.head_repository.full_name == github.repository" in job["if"]
    assert "pull_request.head.repo.full_name == github.repository" in job["if"]
    assert "--auto" not in job["steps"][0]["run"]
    assert job["steps"][0]["env"]["GH_TOKEN"] == "${{ github.token }}"
