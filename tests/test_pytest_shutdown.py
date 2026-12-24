import os
import subprocess  # nosec B404 - bounded offline pytest regression
import sys
import time
from pathlib import Path
import pytest


@pytest.mark.parametrize('target,expected', [
    ('tests/test_amocrm_retry.py', '7 passed'),
    ('tests/test_call_analyzer.py', '27 passed'),
    ('tests/test_customer_360.py', '5 passed'),
])
def test_unit_suite_exits_without_leaking_sqlite_worker(target, expected, tmp_path):
    env = dict(os.environ, SKIP_LIVE='1', ALLOW_LOCAL_RUN='0',
               GITHUB_ACTIONS='false', FORCE_PYTEST_EXIT='0')
    # JUnit is written at session finish, before interpreter shutdown.
    report = tmp_path / "session.xml"
    args = [sys.executable, "-m", "pytest", "-q", f"--junitxml={report}", target]
    with subprocess.Popen(  # nosec B603 - fixed interpreter and test targets
        args, cwd=Path(__file__).resolve().parents[1], env=env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        encoding="utf-8", errors="replace",
    ) as child:
        try:
            deadline = time.monotonic() + 180
            while not report.exists() and time.monotonic() < deadline:
                try:
                    output, _ = child.communicate(timeout=0.5)
                    break
                except subprocess.TimeoutExpired:
                    continue
            else:
                assert report.exists(), f"{target} did not finish its tests within 180s"
                output, _ = child.communicate(timeout=45)
        finally:
            if child.poll() is None:
                child.kill()
                child.communicate()
    assert child.returncode == 0, output
    assert report.exists(), output
    assert expected in output
