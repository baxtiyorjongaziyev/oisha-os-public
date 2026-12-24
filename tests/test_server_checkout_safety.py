"""Server checkout ichidagi ish bazalari workflowlar tomonidan olib qo'yilmasin.

2026-12-21 da ``git stash --include-untracked`` Hetzner checkoutidan asosiy
bazani (data/shared/main.sqlite) va MCP kirish bazalarini olib qo'ygan.
"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
RUNTIME_FILES = (
    "data/shared/main.sqlite",
    "data/shared/main.sqlite-wal",
    "data/shared/main.sqlite-shm",
    "data/crm-mirror/mirror.sqlite",
    "data/amocrm_mcp_oauth.sqlite",
    "data/telegram_mcp_oauth.sqlite",
    "data/amocrm_mcp_audit.jsonl",
    "data/locks/userbot_oneoff.lock",
)


def test_no_workflow_stashes_or_cleans_untracked_files():
    risky = re.compile(r"git\s+(stash\b[^\n]*(-u\b|--include-untracked|--all)|clean\s+-[a-z]*f)")
    offenders = [
        path.name
        for path in sorted(WORKFLOWS.glob("*.y*ml"))
        if risky.search(path.read_text(encoding="utf-8"))
    ]
    assert offenders == []


@pytest.mark.skipif(shutil.which("git") is None, reason="git kerak")
def test_runtime_databases_are_ignored_by_git():
    result = subprocess.run(
        ["git", "check-ignore", "--no-index", *RUNTIME_FILES],
        cwd=ROOT, capture_output=True, text=True, check=False,
    )
    ignored = set(result.stdout.split())
    assert ignored == set(RUNTIME_FILES)
