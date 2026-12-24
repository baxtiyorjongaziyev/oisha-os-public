import json

from scripts.sync_agents_runtime import update_openclaw_config_file


def test_sync_preserves_runtime_choices(tmp_path):
    path = tmp_path / "openclaw.json"
    model = {"primary": "google/current", "fallbacks": ["other/current"]}
    path.write_text(json.dumps({"agents": {"defaults": {"model": model}}}))
    assert update_openclaw_config_file(path)
    assert json.loads(path.read_text())["agents"]["defaults"]["model"] == model
