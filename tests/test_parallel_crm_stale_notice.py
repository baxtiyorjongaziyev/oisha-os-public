"""The stale warning follows the server rule, not a second limit in the page."""
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.test_parallel_crm_console import BOOT, SETUP

SCRIPT = SETUP.replace("leads_fresh:true, leads_checked_at:now,",
                       "leads_fresh:fresh, leads_checked_at:now-900, leads_covered_until:now-900,") \
              .replace("sync:{state,checked_at:now}", "sync:{state:\"ready\",checked_at:now-900}") \
              .replace("let poll,", "let fresh = true, poll,") + BOOT + r"""
setImmediate(()=>{
    // A quiet amoCRM is read every 15 minutes: data of that age is still current.
    assert.equal(nodes.get("notice").className,"");
    assert.match(nodes.get("notice").textContent,/oxirgi tekshiruv/);
    fresh=false;
    poll();
    setImmediate(()=>{
        assert.equal(requests,2);
        assert.equal(nodes.get("notice").className,"warn");
        assert.match(nodes.get("notice").textContent,/Tekshiruv eskirgan/);
    });
});
"""


def test_warning_shows_only_when_the_server_says_the_deals_are_old():
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    templates = Path(__file__).resolve().parents[1] / "src" / "api" / "crm" / "templates"
    done = subprocess.run(["node", "-e", SCRIPT], cwd=templates, capture_output=True,
                          text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stderr
