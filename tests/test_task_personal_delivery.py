import ssl
from datetime import datetime
from unittest.mock import MagicMock

import pytest

from src.services.core.crm.task_notifier import digest, personal
from src.time_utils import get_local_timezone

NOW = datetime(2026, 12, 7, 11, 0, tzinfo=get_local_timezone())


def pair(i, seller=None, tag=None, delta=3600):
    task = {"id": i, "text": f"t{i}", "complete_till": NOW.timestamp() + delta, "entity_type": "leads", "entity_id": i}
    lead = {"id": i, "name": f"Lid{i}.", "_embedded": {"tags": [{"name": tag}] if tag else []}}
    if seller:
        lead["custom_fields_values"] = [{"field_id": 1559389, "values": [{"value": seller}]}]
    return task, lead


@pytest.fixture(autouse=True)
def _no_mail(monkeypatch):
    monkeypatch.delenv("TASK_MAIL_USER", raising=False)
    monkeypatch.delenv("TASK_MAIL_PASSWORD", raising=False)


def test_seller_field_wins_over_tag():
    assert digest._seller_slug(pair(1, "Omeganzerin", tag="Tetamura")[1]) == "omeganzerin"


@pytest.mark.asyncio
async def test_email_off_skips_delivery(monkeypatch):
    mail = MagicMock()
    monkeypatch.setattr(personal, "send_email", mail)
    stats = await personal.send_personal_email([], [pair(1, "Sigmona")], NOW, "j")
    assert stats == {"personal_email_sent": 0}
    mail.assert_not_called()


@pytest.mark.asyncio
async def test_email_to_own_address_only(monkeypatch):
    monkeypatch.setenv("TASK_MAIL_USER", "u@example.test")
    monkeypatch.setenv("TASK_MAIL_PASSWORD", "x")
    mail = MagicMock()
    monkeypatch.setattr(personal, "send_email", mail)
    stats = await personal.send_personal_email([], [pair(1, "Sigmona"), pair(2, "Tetamura")], NOW, "j")
    got = {c.args[0]: c.args[2] for c in mail.call_args_list}
    assert set(got) == {"sigmona@jonbranding.uz", "tetamura@jonbranding.uz"}
    assert "Lid2." not in got["sigmona@jonbranding.uz"]
    assert stats == {"personal_email_sent": 2}


def test_send_email_over_verified_tls(monkeypatch):
    monkeypatch.setenv("TASK_MAIL_USER", "u@example.test")
    monkeypatch.setenv("TASK_MAIL_PASSWORD", "x")
    smtp = MagicMock()
    cls = MagicMock()
    cls.return_value.__enter__.return_value = smtp
    monkeypatch.setattr(personal.smtplib, "SMTP_SSL", cls)
    personal.send_email("a@example.test", "S", "<b>A</b>\nB")
    assert [c[0] for c in smtp.method_calls] == ["login", "send_message"]
    assert cls.call_args.kwargs["context"].verify_mode == ssl.CERT_REQUIRED
    msg = smtp.send_message.call_args.args[0]
    assert msg["To"] == "a@example.test"
    assert "<b>A</b><br>B" in msg.get_body(("html",)).get_content()
