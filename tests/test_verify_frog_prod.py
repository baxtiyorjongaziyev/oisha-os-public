from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import scripts.verify_frog_prod as verify
import src.database as database
import src.schedulers.frog_scheduler as frog_scheduler

ROOT = Path(__file__).resolve().parents[1]


def _patch(monkeypatch, archive, selected):
    db = SimpleNamespace(close=AsyncMock())
    monkeypatch.setattr(database, "get_db", lambda: db)
    monkeypatch.setattr(frog_scheduler, "archive_demo_tasks", archive)
    monkeypatch.setattr(
        frog_scheduler, "preview_daily_frog_brief", AsyncMock(return_value=("Mijoz matni $900", selected))
    )
    return db


def test_script_finds_src_when_run_by_path(tmp_path):
    """Deploy runs the file by path; only scripts/ is on sys.path then."""
    code = (
        "import runpy, sys; sys.path[:] = [p for p in sys.path if p]; "
        f"runpy.run_path({str(ROOT / 'scripts' / 'verify_frog_prod.py')!r}); "
        "import importlib.util as u; assert u.find_spec('src')"
    )
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    done = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr


@pytest.mark.asyncio
async def test_closes_database_and_keeps_client_text_out_of_log(monkeypatch, capsys):
    db = _patch(monkeypatch, AsyncMock(return_value=3), {"title": "Namuna loyiha", "source": "amocrm"})
    assert await verify.verify_prod_frog() == 0
    db.close.assert_awaited_once()
    out = capsys.readouterr().out
    assert "archived_demo_rows=3" in out and "source=amocrm" in out
    assert "Mijoz" not in out and "Namuna" not in out


@pytest.mark.asyncio
async def test_closes_database_when_archive_fails(monkeypatch):
    db = _patch(monkeypatch, AsyncMock(side_effect=RuntimeError("db")), None)
    with pytest.raises(RuntimeError):
        await verify.verify_prod_frog()
    db.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_demo_selection_fails(monkeypatch):
    _patch(monkeypatch, AsyncMock(return_value=0), {"title": "Buyurtmachi A bilan uchrashuv"})
    assert await verify.verify_prod_frog() == 1
