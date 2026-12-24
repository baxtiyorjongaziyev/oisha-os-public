"""Exercise the production restart script exclusively with isolated fake services."""
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).parents[2]


@pytest.mark.skipif(sys.platform == "win32" or not shutil.which("bash"), reason="Bash hosts only")
@pytest.mark.parametrize("failure", ["", "stop", "restart", "start"])
def test_restore_clients_even_on_parent_failure(failure, tmp_path):
    shell = shutil.which("bash")
    fake = tmp_path / "sudo"
    fake.write_text('#!/bin/bash\necho "$*"\n[[ "$2" != "$FAIL" ]]\n', encoding="utf-8")
    fake.chmod(0o700)
    run = subprocess.run(
        [shell, str(ROOT / "deploy/restart_telegram_mcp.sh"), "--remote"],
        env={"PATH": str(tmp_path), "FAIL": failure},
        capture_output=True, text=True, timeout=5, check=False,
    )
    clients = "oisha-telegram-mcp-gateway.service oisha-telegram-remote-mcp.service"
    expected = ["systemctl stop " + clients]
    if failure != "stop":
        expected.append("systemctl restart telegram-mcp-upstream.service")
    expected.append("systemctl start " + clients)
    assert run.stdout.splitlines() == expected
    assert (run.returncode == 0) == (not failure)
