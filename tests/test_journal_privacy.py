"""Jurnalga va ochiq tekshiruv chiqishiga maxfiy kalit hamda telefon raqami tushmaydi."""
import logging
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import requests

from src.api import health
from src.services.core import instagram_agent

BOT = "bot" + "7000000001" + ":" + "AAF" * 11  # oʻylab topilgan
WORKFLOWS = Path(__file__).parents[1] / ".github" / "workflows"


@pytest.mark.asyncio
async def test_access_log_keeps_the_path_but_not_the_query(monkeypatch):
    import uvicorn

    monkeypatch.setitem(sys.modules, "src.api_server", SimpleNamespace(app=None))
    monkeypatch.setattr(uvicorn, "Config", MagicMock())
    monkeypatch.setattr(uvicorn, "Server", lambda config: SimpleNamespace(serve=AsyncMock()))
    log = logging.getLogger("uvicorn.access")
    before = list(log.filters)
    try:
        await health.run_health_check_api()
        assert health._without_query in log.filters
    finally:
        log.filters[:] = before
    record = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
                               ("1.2.3.4:5", "POST", "/webhook/amocrm?token=maxfiy", "1.1", 200), None)
    assert health._without_query(record)
    assert record.getMessage() == '1.2.3.4:5 - "POST /webhook/amocrm HTTP/1.1" 200'


def test_failed_team_message_does_not_print_the_bot_address(monkeypatch):
    log = MagicMock()
    monkeypatch.setattr(instagram_agent, "logger", log)
    monkeypatch.setattr(instagram_agent, "settings", SimpleNamespace(
        CRM_GROUP_ID=-1, CRM_TOPIC_ID=None, BOT_TOKEN=SimpleNamespace(get_secret_value=lambda: BOT)))
    monkeypatch.setattr(instagram_agent.requests, "post",
                        MagicMock(side_effect=requests.ConnectionError(f"url: /{BOT}/sendMessage")))
    instagram_agent.post_crm_message("Salom")
    assert log.error.call_count == 1 and BOT not in str(log.error.call_args)


@pytest.mark.parametrize("name,count", [("hetzner-health.yml", 1), ("hetzner-deploy.yml", 2)])
def test_journal_shown_in_public_runs_is_masked(name, count):
    text = (WORKFLOWS / name).read_text(encoding="utf-8")
    masks = re.findall(r"\| sed -E '([^']+)'", text)
    path = "/home/deploy/oisha-os/src/services/core/instagram/dm_manager.py"
    line = (f"POST /webhook/amocrm?token=maxfiy&x=1 HTTP/1.1 {BOT}/sendMessage +998901234567 +998 90 123-45-67 "
            f"{'kalit' * 9} oddiy matn {path}")
    shown = [subprocess.run(["sed", "-E", mask], input=line, capture_output=True, text=True, check=True).stdout
             for mask in masks if "access_token" in mask]
    assert len(shown) == count
    for out in shown:
        assert not re.search(r"maxfiy|AAF|901234567|123-45|kalit", out)
        assert "/webhook/amocrm" in out and "oddiy matn" in out and path in out
    assert len(re.findall(r'journalctl -u "\$SERVICE_NAME" --no-pager -n \d+', text)) == (2 if name.endswith("health.yml") else count)
