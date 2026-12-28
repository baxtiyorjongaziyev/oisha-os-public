"""Contract tests for Hetzner Mr.Jon (OpenClaw) and Amina (Hermes) deploy artifacts."""

from __future__ import annotations

import json
import pathlib
import re

import yaml

from scripts.hermes_env_guard import HERMES_TELEGRAM_GUARD_VARS

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
DEPLOY_DIR = REPO_ROOT / "deploy"

REAL_SECRET_RE = re.compile(
    r"(\bAIza[0-9A-Za-z_-]{20,}\b|\bsk-[0-9A-Za-z_-]{20,}\b|\bgsk_[0-9A-Za-z_-]{20,}\b|\b\d{8,12}:[A-Za-z0-9_-]{30,}\b)"
)


def _assert_no_real_secrets(path: pathlib.Path) -> str:
    text = path.read_text(encoding="utf-8")
    match = REAL_SECRET_RE.search(text)
    assert match is None, f"Haqiqiy kalit topildi ({path.name}): {match.group(0)[:8]}..."
    return text


def test_systemd_units_exist_and_hardened() -> None:
    oc_unit = DEPLOY_DIR / "systemd" / "openclaw-gateway.service"
    hm_unit = DEPLOY_DIR / "systemd" / "hermes-gateway.service"
    assert oc_unit.is_file()
    assert hm_unit.is_file()

    oc_txt = _assert_no_real_secrets(oc_unit)
    hm_txt = _assert_no_real_secrets(hm_unit)

    assert "User=mrjon" in oc_txt and "Group=mrjon" in oc_txt
    assert "SupplementaryGroups" not in oc_txt
    for line in ("ProtectHome=tmpfs", "NoNewPrivileges=yes", "ProtectSystem=strict", "MemoryMax=",
                 "Requires=mrjon-guard.service", "BindPaths=/var/lib/mrjon:/home/deploy",
                 "UnsetEnvironment=OISHA_API_SECRET CLAUDE_CODE_OAUTH_TOKEN"):
        assert line in oc_txt
    assert "--port 18789 --bind loopback" in oc_txt
    assert "Restart=always" in oc_txt
    assert "EnvironmentFile" not in oc_txt

    assert "User=hermes" in hm_txt
    assert "EnvironmentFile=-/home/hermes/.hermes/.env" in hm_txt
    assert "hermes_cli.main gateway run" in hm_txt
    assert "Restart=always" in hm_txt


def test_openclaw_hetzner_template_and_env_example() -> None:
    cfg_path = DEPLOY_DIR / "openclaw" / "openclaw.hetzner.json"
    rot_script = DEPLOY_DIR / "openclaw" / "mrjon-kalit-yangilash.sh"

    assert cfg_path.is_file()
    assert rot_script.is_file()

    cfg = json.loads(_assert_no_real_secrets(cfg_path))
    model_cfg = cfg["agents"]["defaults"]["model"]
    assert model_cfg["primary"] == "anthropic/claude-sonnet-5"
    assert "google/gemini-3.5-flash" in model_cfg["fallbacks"]
    assert cfg["gateway"]["bind"] == "loopback"
    assert cfg["gateway"]["port"] == 18789
    assert cfg["channels"]["telegram"]["accounts"]["jonclaw"]["enabled"] is True

    rot_txt = _assert_no_real_secrets(rot_script)
    assert "oisha-watchdog.service" in rot_txt
    assert 'as_bot python3 - "$OC_JSON"' in rot_txt and 'as_bot cp -a "$OC_JSON"' in rot_txt
    assert "trap restore_stopped_services EXIT INT TERM" in rot_txt
    assert 'UPSERT_VAL="$val"' in rot_txt
    assert "openclaw models auth paste-token --provider anthropic" in rot_txt


def test_mrjon_cannot_reach_owner_ports() -> None:
    rules = (DEPLOY_DIR / "openclaw" / "guard.nft").read_text(encoding="utf-8")
    assert 'meta skuid "mrjon" jump mrjon' in rules
    assert "tcp dport { 8743, 18789 } accept" in rules
    assert rules.rstrip().endswith("reject\n\t}\n}")
    code = "\n".join(line for line in rules.splitlines() if not line.startswith("#"))
    assert "8765" not in code and "8080" not in code


def test_amina_cannot_reach_owner_telegram_ports() -> None:
    rules = (DEPLOY_DIR / "hermes" / "guard.nft").read_text(encoding="utf-8")
    assert 'meta skuid "hermes" fib daddr type local tcp dport { 8765, 8766 } reject' in rules
    unit = (DEPLOY_DIR / "systemd" / "hermes-gateway.service").read_text(encoding="utf-8")
    assert "Requires=amina-guard.service" in unit
    assert "ExecStartPre=+/usr/sbin/nft list table inet amina_guard" in unit
    setup = (DEPLOY_DIR / "hermes" / "setup.sh").read_text(encoding="utf-8")
    assert "systemctl restart amina-guard.service" in setup


def test_mrjon_migration_leaves_shared_keys_behind() -> None:
    script = (DEPLOY_DIR / "openclaw" / "isolate.sh").read_text(encoding="utf-8")
    assert "--exclude='./.env*'" in script
    assert "models auth logout anthropic:manual" in script
    assert "rollback; exit 1' ERR" in script
    assert 'units/." "$UNITS' not in script  # nusxa /etc/systemd/system ruxsatini oʻzgartirgan edi
    for skill in ("oisha-crm", "oisha-web"):
        text = (DEPLOY_DIR / "openclaw" / "workspace" / "skills" / skill / "SKILL.md").read_text(encoding="utf-8")
        assert "OISHA_API_SECRET" not in text and "oisha-role" in text


def test_hermes_config_env_example_and_setup() -> None:
    cfg_path = DEPLOY_DIR / "hermes" / "config.yaml"
    env_path = DEPLOY_DIR / "hermes" / ".env.example"
    setup_path = DEPLOY_DIR / "hermes" / "setup.sh"
    recovery_doc = DEPLOY_DIR / "HETZNER_THREE_BOTS_RECOVERY.md"

    assert cfg_path.is_file()
    assert env_path.is_file()
    assert setup_path.is_file()
    assert recovery_doc.is_file()

    cfg = yaml.safe_load(_assert_no_real_secrets(cfg_path))
    assert cfg["model"]["provider"] == "anthropic"
    assert cfg["model"]["default"] == "claude-sonnet-5"
    assert cfg["platforms"]["telegram"]["gateway_restart_notification"] is False
    fallback_models = [item["model"] for item in cfg["fallback_providers"]]
    assert "gemini-3.5-flash-lite" in fallback_models
    assert "gemini-3-flash-preview" in fallback_models

    env_txt = _assert_no_real_secrets(env_path)
    env_map = {}
    for line in env_txt.splitlines():
        s = line.strip()
        if s and not s.startswith("#") and "=" in s:
            k, v = s.split("=", 1)
            env_map[k.strip()] = v.strip()

    for key in ("TELEGRAM_BOT_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN", "GEMINI_API_KEY", "GROQ_API_KEY"):
        assert key in env_map

    for guard_key, expected_val in HERMES_TELEGRAM_GUARD_VARS.items():
        if guard_key != "TELEGRAM_MENTION_PATTERNS":
            assert env_map.get(guard_key) == expected_val
        else:
            assert "amin" in env_map.get(guard_key, "")

    setup_txt = _assert_no_real_secrets(setup_path)
    assert '-e "$HERMES_AGENT_DIR"' in setup_txt
    assert "anthropic==0.125.0" in setup_txt
    assert "pydantic==2.14.1" in setup_txt
    assert "hermes-gateway.service" in setup_txt
    assert 'gpasswd -d "$HERMES_USER" deploy' in setup_txt
    _assert_no_real_secrets(recovery_doc)
