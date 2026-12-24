import asyncio
import subprocess
from unittest.mock import AsyncMock, patch

from src.services.core.jamoa_ritm import astra, brain


def test_astra_first_and_router_on_timeout(monkeypatch):
    router = AsyncMock(return_value="Backup")
    monkeypatch.setattr(brain, "_router_generate", router)
    bot = brain.HamrohBrain()
    monkeypatch.setattr(astra, "CLI", astra.Path(__file__))
    with patch.object(astra.subprocess, "run") as run:
        run.return_value.stdout = "Primary"
        assert asyncio.run(bot.answer("Synthetic", [])) == "Primary"
        router.assert_not_awaited()
        args = run.call_args
        assert "gpt-6.3-astra" in args.args[0]
        assert "Synthetic" in args.kwargs["input"]
        assert set(args.kwargs["env"]) == {"HOME", "PATH"}
        run.side_effect = subprocess.TimeoutExpired("codex", 35)
        assert asyncio.run(bot.answer("Synthetic", [])) == "Backup"
        router.assert_awaited_once()
