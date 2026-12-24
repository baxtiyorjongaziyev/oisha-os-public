"""A hung worker thread must not hold the stopped process (and port 8080) open."""
import subprocess  # nosec B404
import sys
import time
from pathlib import Path

_CODE = """
import asyncio, time
from src.bootstrap.orchestration.drain import arm_exit_deadline

async def main():
    asyncio.get_running_loop().run_in_executor(None, time.sleep, 60)
    await asyncio.sleep(0.1)
    arm_exit_deadline(0.5)
    print("armed", time.time(), flush=True)

asyncio.run(main())
"""


def test_process_exits_despite_hung_executor_thread():
    result = subprocess.run(  # nosec B603  # nosemgrep
        [sys.executable, "-c", _CODE],
        cwd=Path(__file__).resolve().parent.parent,
        capture_output=True,
        text=True,
        timeout=50,
    )
    assert result.returncode == 0, result.stderr
    armed_at = float(result.stdout.split("armed ")[1].split()[0])
    assert time.time() - armed_at < 15
