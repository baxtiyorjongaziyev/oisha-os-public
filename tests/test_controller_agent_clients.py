"""Registration alone, with synthetic credentials and no live integrations."""

import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.agents import core
from src.controllers import message_controller as controller


@pytest.fixture
def clients(monkeypatch):
    gemini = Mock(side_effect=lambda **kwargs: object())
    bedrock = Mock(side_effect=lambda **kwargs: object())
    monkeypatch.setattr(core, "genai", SimpleNamespace(Client=gemini))
    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(client=bedrock))
    monkeypatch.setattr(controller.SalesAgent, "_load_products", lambda self: {})
    return gemini, bedrock


def _controller(name="synthetic"):
    instance = object.__new__(controller.MessageController)
    instance.api_keys = {
        "gemini": f" {name} ",
        "aws_access_key": "synthetic-id",
        "aws_secret_key": "synthetic-secret",
        "aws_region": "synthetic-region",
        "bedrock_model_id": "synthetic-model",
    }
    instance.agent_manager = controller.AgentManager(instance.api_keys)
    instance.executor, instance.db = object(), object()
    return instance


def test_registration_shares_only_clients_and_keeps_explicit_key(clients, monkeypatch):
    gemini, bedrock = clients
    monkeypatch.setenv("GOOGLE_API_KEY", "synthetic-other")
    instance = _controller()
    original = instance.api_keys.copy()
    instance._register_all_agents("synthetic prompt")
    agents = list(instance.agent_manager.agents.values())
    assert len(agents) == 22
    gemini.assert_called_once_with(api_key="synthetic")
    bedrock.assert_called_once_with(
        service_name="bedrock-runtime", aws_access_key_id="synthetic-id",
        aws_secret_access_key="synthetic-secret", region_name="synthetic-region",
    )
    assert instance.api_keys == original
    assert all(agent.api_keys == original and agent.executor is instance.executor for agent in agents)
    assert all(agent.db is instance.db and agent.system_prompt.startswith("synthetic prompt") for agent in agents)
    assert len({id(agent.memories) for agent in agents}) == 22
    assert len({id(agent.model_configs) for agent in agents}) == 22
    for provider in ("gemini", "bedrock"):
        assert len({id(agent.model_configs[provider]) for agent in agents}) == 22
        assert len({id(agent.model_configs[provider]["client"]) for agent in agents}) == 1

    other = _controller("other")
    other._register_all_agents("other")
    instance._register_all_agents("new prompt")
    assert gemini.call_count == bedrock.call_count == 3
    assert [call.kwargs["api_key"] for call in gemini.call_args_list] == ["synthetic", "other", "synthetic"]
    for provider in ("gemini", "bedrock"):
        sales = [agents[0], other.agent_manager.get_agent("sales"), instance.agent_manager.get_agent("sales")]
        assert len({id(agent.model_configs[provider]["client"]) for agent in sales}) == 3


def test_absent_optional_bedrock_is_reported_once(clients, monkeypatch, caplog):
    monkeypatch.setitem(sys.modules, "boto3", None)
    instance = _controller()
    instance._register_all_agents("synthetic")
    assert sum("Failed to initialize Bedrock" in record.message for record in caplog.records) == 1
    assert all("bedrock" not in agent.model_configs for agent in instance.agent_manager.agents.values())
    assert clients[0].call_count == 1


def test_specialized_settings_and_custom_constructors_survive(clients, monkeypatch):
    custom = object()

    class Specialist(controller.SupportAgent):
        def __init__(self, *args):
            super().__init__(*args)
            self.model_configs["gemini"].update(model="special", temperature=0.2)
            self.model_configs["bedrock"] = {"model": "own", "client": custom}

    monkeypatch.setattr(controller, "SupportAgent", Specialist)
    stub = SimpleNamespace(agent_id="researcher")
    constructor = Mock(return_value=stub)
    monkeypatch.setattr(controller, "ResearcherAgent", constructor)
    instance = _controller()
    instance._register_all_agents("synthetic")
    assert constructor.call_args.args[2] == instance.api_keys
    agents = instance.agent_manager.agents
    assert agents["researcher"] is stub
    special = agents["support"].model_configs
    assert special["gemini"] == {
        "model": "special", "temperature": 0.2, "client": agents["sales"].model_configs["gemini"]["client"],
    }
    assert special["bedrock"] == {"model": "own", "client": custom}
    assert agents["sales"].model_configs["bedrock"]["model"] == "synthetic-model"


def test_missing_provider_keys_do_not_create_clients(clients):
    instance = _controller()
    instance.api_keys.clear()
    instance._register_all_agents("synthetic")
    for agent in instance.agent_manager.agents.values():
        assert agent.model_configs["gemini"]["client"] is None
        assert "bedrock" not in agent.model_configs
    for client in clients:
        client.assert_not_called()
