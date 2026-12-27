"""Instagram webhook tekshiruvi: chiqishda maxfiy maʼlumot yoʻqligi va sanoq toʻgʻriligi."""
import asyncio
import io
import logging
import sqlite3
import subprocess
import time
from unittest.mock import AsyncMock, MagicMock

import httpx
import structlog

from scripts.prod import instagram_webhook_probe as probe
from src.services.core.instagram import api_helpers, lead_dialog
from src.services.core.instagram_agent import send_ig_private_reply
from src.services.core.jamoa_ritm import astra


def test_missing_instagram_object_is_reported():
    lines = probe.subscription_lines({"data": [{
        "object": "page", "active": True, "fields": [{"name": "leadgen", "version": "v25.0"}],
        "callback_url": "https://oisha.jonbranding.uz/api/instagram/webhook"}]})
    assert lines == ["object=page active=True our_url=True fields=leadgen", "object=instagram MISSING"]


def test_foreign_callback_is_flagged_without_printing_it():
    lines = probe.subscription_lines({"data": [{
        "object": "instagram", "active": True, "fields": [{"name": "messages"}],
        "callback_url": "https://example.com/hook"}]})
    assert lines == ["object=instagram active=True our_url=False fields=messages"]


def test_posts_are_counted_by_source_and_status():
    text = "\n".join([
        '1.1.1.1 - - [x] "POST /api/instagram/webhook HTTP/1.1" 200 15 "-" "facebookexternalua"',
        '1.1.1.1 - - [x] "POST /api/instagram/webhook HTTP/2.0" 403 15 "-" "curl/8"',
        '1.1.1.1 - - [x] "GET /api/instagram/webhook HTTP/1.1" 403 15 "-" "curl/8"',
    ])
    assert probe.count_posts(text) == {"meta_200": 1, "other_403": 1}


def test_error_code_hides_message():
    assert probe.error_code({"error": {"code": 3, "error_subcode": 2534048, "message": "secret"}}) == "3/2534048"
    assert probe.error_code({}) == "none"


def test_messages_that_arrive_through_the_crm_are_counted_by_channel():
    counts = probe.count_markers("\n".join([
        "CRM chat message channel=instagram text=True", "CRM chat message channel=instagram text=False",
        "CRM chat message channel=other text=True",
        "IG Direct inbound message subscription confirmed=True",
        "IG Direct inbound message subscription confirmed=False"]))
    assert (counts["crm_instagram"], counts["crm_other"]) == (2, 1)
    assert counts["crm_instagram_text"] == 1
    assert (counts["crm_subscribed"], counts["crm_not_subscribed"]) == (1, 1)


def test_event_kinds_are_summed_from_the_log():
    text = "\n".join([
        '{"kinds": "instagram.standby.message=2", "event": "[META] webhook kinds"}',
        '{"kinds": "instagram.messaging.echo=1 instagram.standby.message=1", "event": "[META] webhook kinds"}',
        '{"kinds": "page.changes.leadgen=9", "event": "something else"}'])
    assert probe.count_kinds(text) == {"instagram.messaging.echo": 1, "instagram.standby.message": 3}


def test_model_answers_and_failures_are_counted_from_the_real_log(caplog, monkeypatch, tmp_path):
    """Belgi jurnaldagi haqiqiy qatorga mos: model nomi oʻzgarsa, sinov buni koʻrsatadi."""
    cli = tmp_path / "codex"
    cli.write_text("")
    monkeypatch.setattr(astra, "CLI", cli)

    def out_of_limit(_request):
        raise subprocess.CalledProcessError(1, "codex")

    with caplog.at_level("INFO"):
        monkeypatch.setattr(astra, "_run", lambda _request: "javob")
        asyncio.run(astra.generate_answer("s", "p", instagram=True))
        asyncio.run(astra.generate_answer("s", "p"))  # jamoa boti, Instagram emas
        monkeypatch.setattr(astra, "_run", out_of_limit)
        asyncio.run(astra.generate_answer("s", "p", instagram=True))
        asyncio.run(astra.generate_answer("s", "p", instagram=True))
    counts = probe.count_markers(caplog.text)
    assert (counts["model_ok"], counts["model_failed"]) == (1, 2)


def test_direct_lines_are_counted_from_the_real_log(monkeypatch):
    """Matn va harflar jurnalda qanday yozilsa, shunday sanaladi."""
    out = io.StringIO()
    printed = structlog.wrap_logger(structlog.PrintLogger(out), processors=[structlog.processors.JSONRenderer()])
    monkeypatch.setattr(api_helpers, "logger", printed)
    monkeypatch.setattr(lead_dialog, "logger", printed)
    for code in (200, 200, 400):
        monkeypatch.setattr(api_helpers.requests, "post", lambda *a, code=code, **k: MagicMock(status_code=code, text=""))
        send_ig_private_reply("17900", "salom", "t")
    monkeypatch.setenv("INSTAGRAM_LEAD_DIALOG_ENABLED", "1")
    monkeypatch.setattr(lead_dialog, "_next_check", 0.0)
    monkeypatch.setattr(lead_dialog, "_readable", False)
    monkeypatch.setattr(lead_dialog.requests, "get", lambda *a, **k: MagicMock(status_code=200, json=lambda: {"data": []}))
    db = MagicMock(get_state=AsyncMock(return_value={"1": {"opened": time.time(), "seen": time.time()}}))
    asyncio.run(lead_dialog.poll_dialogs(db, "t"))  # Meta xato bermaydi, lekin suhbatni boʻsh koʻrsatadi
    counts = probe.count_markers(out.getvalue())
    assert (counts["private_reply_ok"], counts["private_reply_failed"]) == (2, 1)
    assert (counts["dialog_unreadable"], counts["dialog_readable"]) == (1, 0)


def test_spending_is_counted_from_the_answers():
    text = (
        "[IG-CLAUDE] response received tokens_in=1000000 tokens_out=50000\n"
        "[IG-CLAUDE] response received tokens_in=250000 tokens_out=0\n"
        "[IG-CLAUDE] failed: anthropic:400 HTTPStatusError\n"
    )
    assert probe.claude_cost(text) == "answers=2 usd=6.00"
    assert probe.claude_cost("") == "answers=0 usd=0.00"


def test_crm_bots_are_counted_without_their_names():
    items = [
        {"id": 1, "name": "Maxfiy", "type_functionality": "regular", "settings": {"active": True}},
        {"id": 2, "name": "Maxfiy", "type_functionality": "greeting", "settings": []},
        {"id": 3, "name": "Maxfiy", "type_functionality": "regular", "settings": {"active": True}},
        {"id": 4, "name": "Maxfiy", "type_functionality": "Maxfiy tur", "settings": {"active": True}},
        "buzuq",
    ]
    line = probe.bots_line(200, {"_embedded": {"items": items}})
    assert line == "200 total=4 greeting_off=1 other_on=1 regular_on=2"
    assert probe.bots_line(204, {}) == "204 total=0"
    assert probe.bots_line(403, {"title": "Forbidden", "_embedded": []}) == "403 total=0"


def test_crm_key_is_only_read_never_renewed(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("AMOCRM_ACCESS_TOKEN", raising=False)
    assert probe.crm_key() == ""
    (tmp_path / "data").mkdir()
    saved = tmp_path / "data" / "amocrm_token.json"
    saved.write_text('{"access_token": "fayldagi", "refresh_token": "r"}')
    assert probe.crm_key() == "fayldagi"
    assert saved.read_text() == '{"access_token": "fayldagi", "refresh_token": "r"}'
    saved.write_text("[]")
    assert probe.crm_key() == ""
    monkeypatch.setenv("AMOCRM_ACCESS_TOKEN", "uzoq")
    assert probe.crm_key() == "uzoq"


def test_a_failed_request_does_not_stop_the_check(capsys, monkeypatch):
    """Bitta manzil ishlamasa ham keyingi sanoqlar chiqishi kerak, manzil esa jurnalga tushmaydi."""
    original_filters = list(logging.getLogger("httpx").filters)
    for error in (httpx.InvalidURL("maxfiy"), httpx.ConnectError("maxfiy"), ValueError("maxfiy")):
        def broken(*_args, _error=error, **_kwargs):
            raise _error

        monkeypatch.setattr(probe.httpx, "get", broken)
        assert probe._fetch("https://maxfiy.example", "kalit") == (0, {})
        assert logging.getLogger("httpx").filters == original_filters
    out = capsys.readouterr().out
    assert out.count("request failed") == 3
    assert "maxfiy" not in out and "kalit" not in out


def test_httpx_does_not_log_probe_urls(caplog, monkeypatch):
    def reply(_request):
        return httpx.Response(400, json={"error": {"code": 100}})

    url = "https://example.invalid/debug_token?input_token=local-probe-marker"
    with httpx.Client(transport=httpx.MockTransport(reply), trust_env=False) as client:
        monkeypatch.setattr(probe.httpx, "get", client.get)
        with caplog.at_level(logging.INFO, logger="httpx"):
            assert probe._fetch(url, "dummy") == (400, {"error": {"code": 100}})
            client.get("https://example.invalid/ordinary")

    assert "debug_token" not in caplog.text
    assert "local-probe-marker" not in caplog.text
    assert "example.invalid/ordinary" in caplog.text


def test_an_empty_answer_keeps_its_status(monkeypatch):
    """amoCRMʼda bot boʻlmasa 204 va boʻsh javob keladi."""
    monkeypatch.setattr(probe.httpx, "get", lambda *_a, **_k: httpx.Response(204))
    assert probe._fetch("https://crm.example", "kalit") == (204, {})


def test_crm_events_are_listed_without_the_address_and_its_key():
    hooks = [{"destination": "https://oisha.jonbranding.uz/webhook/amocrm?token=maxfiy", "disabled": False,
              "settings": ["add_message", "add_outgoing_message"]},
             {"destination": "https://example.com/x?token=begona", "settings": ["add_lead"]}]
    assert probe.hook_events(200, {"_embedded": {"webhooks": hooks}}) == "200 | add_message,add_outgoing_message"
    assert probe.hook_events(401, {}) == "401"
    hooks[0]["disabled"] = True
    assert probe.hook_events(200, {"_embedded": {"webhooks": hooks[:1]}}).endswith(" OFF")


def test_direct_log_shows_reasons_but_never_foreign_text(caplog):
    crm_deal_log = logging.getLogger("src.services.core.instagram.crm_deal")
    with caplog.at_level(logging.INFO):
        crm_deal_log.info("[IG-CRM] ready field=%s bot=%s", 11, 22)
        crm_deal_log.warning("[IG-CRM] deferred: %s %s", "NotSent", "bot refused 400")
    lines = [f"2026-12-23T18:05:0{n}+05:00 host python[7]: INFO - {row.getMessage()}" for n, row in enumerate(caplog.records)]
    lines += ["2026-12-23T18:05:09+05:00 host python[7]: INFO - [IG-CRM] held: «Салом» +998", "boshqa qator"]
    assert probe.crm_log("\n".join(lines)) == [
        "  18:05:00 ready field=11 bot=22", "  18:05:01 deferred: NotSent bot refused 400", "  18:05:09 held:"]
    assert probe.crm_log("\n".join(lines), last=1) == ["  18:05:09 held:"]


def test_direct_answers_are_counted_by_state_from_the_real_tables(monkeypatch, tmp_path):
    from src.services.core.instagram import crm_inbox

    path, now = tmp_path / "chat.db", int(time.time())
    monkeypatch.setenv("OISHA_CHAT_DB_PATH", str(path))
    assert probe.crm_talks(path, now) == "OperationalError" and not path.exists()  # tekshiruv bazani oʻzi ochmaydi
    crm_inbox._add("m1", "chat", 5, 7, "Ali", crm_inbox.CLIENT, "Salom", now)
    talk, = crm_inbox.waiting(now, pause=0, human_wait=1, window=86400)
    assert crm_inbox.claim(talk, "Logo nomi bormi?", now)
    crm_inbox._add("m2", "chat", 5, 7, "", crm_inbox.TEAM, "Logo nomi bormi?", now)
    assert probe.crm_talks(path, now) == "answers={'yuborildi': 1} messages_3h={'mijoz': 1, 'oisha': 1}"
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT COUNT(*) FROM ig_crm_answers").fetchone()[0] == 1
