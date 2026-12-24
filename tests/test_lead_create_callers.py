"""Remaining AmoCRM lead creators no longer pass kwargs create_lead rejects (audit 2026-11-07)."""
from __future__ import annotations

import ast
import inspect
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.services.core.crm.amocrm.leads_create import AmoCRMLeadsCreateMixin
from src.services.core.leads.scraper.dialog_sync import DialogSyncMixin

ROOT = Path(__file__).resolve().parents[1]


def _call_kwargs(rel_path: str, method: str) -> list[set[str]]:
    tree = ast.parse((ROOT / rel_path).read_text(encoding="utf-8"))
    return [
        {kw.arg for kw in node.keywords if kw.arg}
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == method
    ]


@pytest.mark.parametrize(
    "rel_path",
    [
        "src/commands/sync.py",
        "src/services/core/leads/scraper/dialog_sync.py",
        "src/services/core/action_parser.py",
        "src/agents/agent_tools/crm_actions.py",
    ],
)
@pytest.mark.parametrize("method", ["create_lead", "ensure_lead", "create_standalone_lead"])
def test_lead_calls_only_use_accepted_kwargs(rel_path, method):
    accepted = set(inspect.signature(getattr(AmoCRMLeadsCreateMixin, method)).parameters) - {"self"}
    for kwargs in _call_kwargs(rel_path, method):
        assert kwargs <= accepted, f"{rel_path}: {method}() got {sorted(kwargs - accepted)}"


def _dm_syncer(amocrm) -> DialogSyncMixin:
    syncer = DialogSyncMixin.__new__(DialogSyncMixin)
    syncer.amocrm = amocrm
    syncer.message_controller = None
    syncer.db = MagicMock(set_crm_synced=AsyncMock())
    return syncer


DIALOG = SimpleNamespace(id=11, name="Ali", entity=SimpleNamespace(username="ali"))


@pytest.mark.asyncio
@pytest.mark.parametrize("ok,state", [(True, "skipped"), (True, "duplicate"), (False, "pending")])
async def test_dm_sync_goes_through_hunter_and_never_creates(monkeypatch, ok, state):
    from src.services.core.leads import hunter

    submit = AsyncMock(return_value=hunter.WriteResult(ok, state))
    monkeypatch.setattr(hunter.HunterWriter, "submit", submit)
    amocrm = MagicMock(ensure_lead=AsyncMock(), create_standalone_lead=AsyncMock())
    syncer = _dm_syncer(amocrm)

    assert await syncer._dm_save_to_crm(DIALOG, "998901112233", "HOT", {"summary": "x"}) is ok

    assert submit.await_args.args[0].source == "telegram_dm"
    amocrm.ensure_lead.assert_not_awaited()
    amocrm.create_standalone_lead.assert_not_awaited()
    assert syncer.db.set_crm_synced.await_count == int(ok)
