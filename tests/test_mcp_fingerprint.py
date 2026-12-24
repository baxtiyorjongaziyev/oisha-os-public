"""MCP services restart on deploy only when their own code changes, so a deploy
of other Oisha parts does not drop connected Claude clients."""

import importlib.util
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github/workflows/hetzner-deploy.yml"


def _load():
    spec = importlib.util.spec_from_file_location("mcp_fingerprint", ROOT / "scripts/mcp_fingerprint.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _tree(tmp_path: Path) -> Path:
    files = {
        "scripts/run_x.py": "from src.a.server import build\n",
        "src/__init__.py": "from .common import log\n",
        "src/common.py": "log = 1\n",
        "src/a/__init__.py": "from . import extra\n",
        "src/a/extra.py": "e = 1\n",
        "src/a/server.py": "def build():\n    from src.a.helper import h\n    return h\n",
        "src/a/helper.py": "h = 1\n",
        "src/other.py": "x = 1\n",
        "unit.service": "[Service]\n",
    }
    for rel, text in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return tmp_path


def test_hash_follows_imports_but_not_unrelated_files(tmp_path, monkeypatch):
    m = _load()
    root = _tree(tmp_path)
    monkeypatch.setattr(m, "ROOT", root)
    entry, unit = root / "scripts/run_x.py", root / "unit.service"
    names = {p.relative_to(root).as_posix() for p in m.repo_modules(entry)}
    assert {"src/a/server.py", "src/a/helper.py", "src/a/__init__.py",
            "src/common.py", "src/a/extra.py"} <= names
    assert "src/other.py" not in names
    first = m.fingerprint(entry, [unit])
    (root / "src/other.py").write_text("x = 2\n", encoding="utf-8")
    assert m.fingerprint(entry, [unit]) == first
    (root / "src/a/helper.py").write_text("h = 2\n", encoding="utf-8")
    second = m.fingerprint(entry, [unit])
    assert second != first
    unit.write_text("[Service]\nRestart=always\n", encoding="utf-8")
    assert m.fingerprint(entry, [unit]) != second


def test_brain_connector_covers_its_real_modules():
    m = _load()
    names = {p.relative_to(m.ROOT).as_posix() for p in m.repo_modules(ROOT / "scripts/run_brain_mcp.py")}
    assert "src/services/core/brain_mcp/vault.py" in names
    assert "src/services/core/amocrm_mcp/oauth.py" in names
    # src/__init__.py imports these relatively at startup.
    assert "src/common/logger.py" in names or "src/common/logger/__init__.py" in names


def test_deploy_restarts_mcp_connectors_only_on_change():
    text = WORKFLOW.read_text(encoding="utf-8")
    for unit in ("oisha-brain-mcp", "oisha-amocrm-mcp", "oisha-instagram-mcp"):
        assert not re.search(rf"systemctl restart {unit}\.service", text), unit
        assert f"restart_mcp_if_changed {unit} " in text
    assert "scripts/mcp_fingerprint.py" in text
