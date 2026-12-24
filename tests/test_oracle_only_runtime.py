from pathlib import Path

import re


ROOT = Path(__file__).resolve().parents[1]


def test_cloud_run_cleanup_workflow_removed():
    """Cloud Run service was deleted — the cleanup workflow should no longer exist."""
    workflow = ROOT / ".github" / "workflows" / "delete-cloud-run.yml"
    assert not workflow.exists(), (
        "delete-cloud-run.yml still exists but Cloud Run service was deleted. "
        "Remove this workflow file."
    )


def test_legacy_gcp_scripts_require_explicit_opt_in():
    guarded_files = [
        ROOT / "scripts" / "deploy-final.bat",
        ROOT / "scripts" / "setup-ci-cd.sh",
        ROOT / "scripts" / "reanimate_bot.py",
        ROOT / "scripts" / "sync_secrets_to_gcp.py",
    ]

    # Ba'zi skriptlar tarixdan olib tashlangan (secret tozalash). O'chirilgan
    # skript GCP'ga umuman kira olmaydi, ya'ni kafolat baribir bajarilgan —
    # shuning uchun yo'qligi xato emas. Mavjudlari uchun tekshiruv kuchida
    # qoladi, ya'ni kimdir skriptni qaytarsa opt-in talabi darhol tiklanadi.
    present = [path for path in guarded_files if path.exists()]
    assert present, (
        "guarded_files ro'yxatidagi hech bir fayl topilmadi — ro'yxat "
        "eskirgan bo'lsa kerak, testni yangilang"
    )

    for path in present:
        text = path.read_text(encoding="utf-8")
        assert "OISHA_ALLOW_GCP" in text, f"{path} must require explicit GCP opt-in"


def test_health_check_defaults_to_oracle_local_service():
    text = (ROOT / "scripts" / "health_check.py").read_text(encoding="utf-8")

    assert "http://127.0.0.1:8080/healthz/" in text
    assert "oisha-master-bot-4h4lsnzlsq-ey.a.run.app" not in text


def test_oracle_deploy_does_not_materialize_google_credentials():
    text = (ROOT / ".github" / "workflows" / "hetzner-deploy.yml").read_text(
        encoding="utf-8"
    )

    assert "GOOGLE_SERVICE_ACCOUNT_JSON" not in text
    assert "GOOGLE_APPLICATION_CREDENTIALS" not in text
    assert "GSHEET_CREDS_FILE" not in text
    assert "rm -f service_account.json data/service_account.json" in text


def test_oracle_deploy_delegates_bot_ingress_to_cloud_head():
    text = (ROOT / ".github" / "workflows" / "hetzner-deploy.yml").read_text(
        encoding="utf-8"
    )

    # Aiogram remains the outbound Bot API adapter, but Oracle must never poll
    # or register @jonairobot's webhook after the cloud head owns ingress.
    assert "TELEGRAM_BOT_RUNTIME_BACKEND=aiogram" in text
    assert "vars.TELEGRAM_BOT_INGRESS_MODE || 'polling'" in text
    assert "TELEGRAM_BOT_INGRESS_MODE=${TELEGRAM_BOT_INGRESS_MODE}" in text
    assert "TELEGRAM_BOT_INGRESS_MODE=disabled" not in text
    assert "TELEGRAM_ADMIN_AIOGRAM_DISPATCHER_ENABLED=true" in text


def test_no_hardcoded_telegram_bot_token_in_recovery_scripts():
    scripts = ROOT / "scripts"
    targets = [scripts / "prod" / "userbot_qayta_ulash.py", *scripts.glob("reanimate_bot.py")]
    for script in targets:
        source = script.read_text(encoding="utf-8")
        assert "7100000010:" not in source
        assert not re.search(r"(?<!\d)\d{7,12}:[\w-]{30,}", source)
