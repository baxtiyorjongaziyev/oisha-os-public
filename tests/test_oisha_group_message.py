"""Oisha nomidan guruhga xabar: faqat ruxsat berilgan boʻlim, matn jurnalga chiqmaydi (Telegramga ulanmaydi)."""
import json
from pathlib import Path

import pytest
import yaml

from scripts.prod import oisha_group_message as tool
from src.services.core.telegram.ai_features import bot_api_client

SECRET = "Kappanboy, maxfiy savol @kappan_kappayo"


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    calls = []

    def _run(inputs, error=None):
        async def call(self, method, payload=None):
            calls.append((method, payload))
            if error:
                raise error
            return {"message_id": 77}

        event = tmp_path / "event.json"
        event.write_text(json.dumps({"inputs": inputs}), encoding="utf-8")
        monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
        monkeypatch.setattr("dotenv.load_dotenv", lambda **_: True)
        monkeypatch.setenv("BOT_TOKEN", "1:FAKE")
        monkeypatch.setattr(bot_api_client.TelegramBotAPI10Client, "call", call)
        return tool.main(), capsys.readouterr().out, calls

    return _run


@pytest.mark.parametrize("target, chat_id, topic_id", [
    ("umumiy-tekshiruv", -1009000001016, 870),
    ("moliya-chiqim", -1009000001010, 4),
])
def test_sends_once_to_the_named_topic(run, target, chat_id, topic_id):
    code, out, calls = run({"target": target, "text": f"  {SECRET}\n"})
    assert code == 0 and "message_id=77" in out
    [(method, payload)] = calls
    assert method == "sendMessage"
    assert (payload["chat_id"], payload["message_thread_id"], payload["text"]) == (chat_id, topic_id, SECRET)


@pytest.mark.parametrize("inputs", [
    {"target": "-100123", "text": SECRET},
    {"target": "umumiy-tekshiruv", "text": "   "},
    {"target": "umumiy-tekshiruv", "text": "a" * (tool.MAX_LENGTH + 1)},
    {},
])
def test_bad_request_sends_nothing(run, inputs):
    code, out, calls = run(inputs)
    assert code == 2 and not calls and SECRET not in out


def test_failure_is_not_retried_and_leaks_nothing(run):
    code, out, calls = run({"target": "umumiy-tekshiruv", "text": SECRET}, RuntimeError(f"1:FAKE {SECRET}"))
    assert code == 1 and len(calls) == 1
    assert "RuntimeError" in out and SECRET not in out and "FAKE" not in out


def test_workflow_is_owner_only_and_never_prints_text():
    raw = Path(".github/workflows/oisha-group-message.yml").read_text(encoding="utf-8")
    flow = yaml.safe_load(raw)
    assert list(flow[True]) == ["workflow_dispatch"]
    assert flow[True]["workflow_dispatch"]["inputs"]["target"]["options"] == list(tool.TARGETS)
    job = flow["jobs"]["send"]
    assert "refs/heads/main" in job["if"] and "github.repository_owner" in job["if"]
    assert "${{" not in str(job["steps"]) and "secrets." not in raw
