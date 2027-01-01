"""Run synthetic backup regressions without the application's .env-loading conftest."""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

TESTS = ("test_db_backup.py", "test_config_backup.py", "test_backup_safety.py", "test_backup_publication.py")


def main() -> int:
    root = Path(__file__).resolve().parent.parent
    with TemporaryDirectory(prefix="oisha-synthetic-tests-") as folder:
        stage = Path(folder)
        for name in TESTS:
            shutil.copyfile(root / "tests" / name, stage / name)
        (stage / "conftest.py").write_text(
            "import socket\n"
            "def deny(*args, **kwargs):\n"
            "    raise AssertionError('network is disabled in synthetic backup tests')\n"
            "socket.socket.connect = deny\n"
            "socket.socket.connect_ex = deny\n"
            "socket.getaddrinfo = deny\n",
        )
        env = {name: os.environ[name] for name in ("PATH", "LANG", "LC_ALL", "SYSTEMROOT") if name in os.environ}
        env.update({"PYTHONPATH": str(root), "SKIP_LIVE": "1", "ALLOW_LOCAL_RUN": "0",
                    "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"})
        previous_env, previous_path = dict(os.environ), list(sys.path)
        try:
            os.environ.clear()
            os.environ.update(env)
            sys.path.insert(0, str(root))
            import pytest

            return int(pytest.main(["-c", "/dev/null", "--confcutdir", folder, "-q", "--tb=short", folder]))
        finally:
            os.environ.clear()
            os.environ.update(previous_env)
            sys.path[:] = previous_path



if __name__ == "__main__":
    raise SystemExit(main())
