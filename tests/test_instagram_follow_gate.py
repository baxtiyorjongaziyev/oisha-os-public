"""Obuna-darvoza: izoh -> DM -> «tayyor» -> obuna tekshiruvi -> havola -> lid."""
import asyncio

import pytest

from src.services.core import instagram_agent
from src.services.core.instagram import follow_gate, follow_gate_store as store, webhook_processor

REEL = "https://www.instagram.com/reel/DgYJeqgtWXb/"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("OISHA_IG_FLOW_DB_PATH", str(tmp_path / "flows.db"))
    sent, notes, leads = [], [], []
    follows = {"value": False}
    ok = {"value": True}
    monkeypatch.setattr(follow_gate, "_post", lambda r, m, t, tag: (sent.append((r, m)) or True) and ok["value"])
    monkeypatch.setattr(follow_gate, "is_following", lambda u, t: follows["value"])
    monkeypatch.setattr(instagram_agent, "reply_to_comment", lambda c, t, tok: notes.append(("ack", t)) or True)
    monkeypatch.setattr(instagram_agent, "notify_crm", lambda *a: notes.append(a))

    async def fake_sync(name, phone, lead_name, details, source="", ig_user_id="", callbacks=(), direct=False):
        assert direct
        if len(callbacks) > 1:
            leads.append({"callbacks": callbacks})
        leads.append({"phone": phone, "source": source, "details": details})
        return 77

    from src.services.core.instagram import lead_qualifier
    monkeypatch.setattr(lead_qualifier, "sync_lead_to_amocrm", fake_sync)
    flow = store.save_flow({"keywords": "nom, NOM tekshir", "video_code": "SJ-05",
                            "material_url": "https://jonbranding.uz/qollanma", "lead_enabled": True,
                            "lead_niches": "Kiyim, Kafe"})
    return {"sent": sent, "notes": notes, "leads": leads, "follows": follows, "flow": flow, "ok": ok}


def run(coro):
    return asyncio.run(coro)


def comment(text="NOM", cid="c1", user="u1"):
    return follow_gate.try_comment(REEL, comment_id=cid, comment_text=text, commenter_id=user,
                                   commenter_name="ali", access_token="tok")


def test_clean_flow_validates():
    with pytest.raises(ValueError):
        store.clean_flow({"keywords": "", "material_url": "https://x"})
    with pytest.raises(ValueError):
        store.clean_flow({"keywords": "nom", "material_url": "http://x"})
    flow = store.clean_flow({"keywords": "Nom,  nom ,BRAND", "material_url": "https://x",
                             "active": "false", "lead_enabled": "0"})
    assert flow["keywords"] == ["nom", "brand"] and flow["name"] == "NOM"
    assert flow["active"] is False and flow["lead_enabled"] is False
    with pytest.raises(ValueError):
        store.clean_flow({"keywords": "nom", "material_url": "https://x/" + "a" * 500, "material_text": "b" * 640})


def test_keyword_matching(env):
    flow = env["flow"]
    assert follow_gate.keyword_matches(flow, "Nom!")
    assert follow_gate.keyword_matches(flow, "nom Luna")
    assert not follow_gate.keyword_matches(flow, "nomer qancha")


def test_comment_sends_one_private_reply(env):
    assert run(comment()) == "sent"
    assert run(comment()) == "held"  # Meta qayta yuborsa ham ikkinchi DM yoʻq
    assert env["sent"] == [({"comment_id": "c1"}, {"text": store.DEFAULT_TEXTS["dm_text"]})]
    assert store.get_session("u1")["state"] == "await_reply"
    assert run(comment("salom", cid="c2")) is None


def test_reel_specific_flow_wins(env):
    specific = store.save_flow({"keywords": "nom", "reel_shortcode": "DgYJeqgtWXb",
                                "material_url": "https://x.uz/a"})
    assert follow_gate.match_flow(REEL, "nom")["id"] == specific["id"]
    assert follow_gate.match_flow("https://www.instagram.com/reel/Other123/", "nom")["id"] == env["flow"]["id"]
    assert follow_gate.match_flow("https://www.instagram.com/p/Photo123/", "nom") is None  # oddiy post


def test_not_following_then_button_then_link(env):
    run(comment())
    env["sent"].clear()
    assert run(follow_gate.handle_message("u1", "tayyor", "tok"))
    card = env["sent"][-1][1]["attachment"]["payload"]["elements"][0]
    assert card["buttons"][0]["payload"] == f"FG1:CHECK:{env['flow']['id']}"
    env["follows"]["value"] = True
    assert run(follow_gate.handle_postback("u1", card["buttons"][0]["payload"], "tok"))
    texts = [m.get("text", "") for _, m in env["sent"]]
    assert any("https://jonbranding.uz/qollanma" in t for t in texts)
    assert store.get_session("u1")["state"] == "done"
    assert not run(follow_gate.handle_message("u1", "rahmat", "tok"))  # endi oddiy AI


def test_follow_check_error_does_not_send_link(env, monkeypatch):
    run(comment())
    monkeypatch.setattr(follow_gate, "is_following", lambda u, t: None)
    run(follow_gate.handle_message("u1", "tayyor", "tok"))
    assert not any("qollanma" in str(m) for _, m in env["sent"])


def test_lead_flow_to_amocrm(env):
    env["follows"]["value"] = True
    run(comment())
    run(follow_gate.handle_message("u1", "tayyor", "tok"))
    fid = env["flow"]["id"]
    run(follow_gate.handle_postback("u1", f"FG1:LEAD:{fid}", "tok"))
    run(follow_gate.handle_message("u1", "LUNA", "tok"))
    assert env["sent"][-1][1]["quick_replies"][0]["title"] == "Kiyim"
    run(follow_gate.handle_message("u1", "Kiyim", "tok"))
    before = len(env["sent"])
    assert not run(follow_gate.handle_message("u1", "Narxi qanday?", "tok"))
    assert len(env["sent"]) == before
    assert store.get_session("u1")["state"] == "lead_phone"
    run(follow_gate.handle_message("u1", "+998 90 123-45-67 A, 91 222 33 44 B", "tok"))
    assert env["leads"].pop(0) == {"callbacks": ("+998901234567", "+998912223344")}
    assert env["leads"] == [{"phone": "+998901234567", "source": "Instagram SJ-05",
                             "details": env["leads"][0]["details"]}]
    assert "Brend nomi: LUNA" in env["leads"][0]["details"] and "Soha: Kiyim" in env["leads"][0]["details"]
    assert store.get_session("u1")["state"] == "lead_done"


def test_foreign_postback_ignored(env):
    assert not run(follow_gate.handle_postback("u1", "OTHER:1", "tok"))


def test_webhook_extracts_postbacks():
    entry = {"messaging": [{"sender": {"id": "u1"}, "postback": {"title": "Obuna boʻldim", "payload": "FG1:CHECK:1"}},
                           {"sender": {"id": "u2"}, "message": {"text": "salom"}}]}
    assert webhook_processor._iter_postbacks(entry) == [("u1", "FG1:CHECK:1")]


def test_session_expires(env):
    run(comment())
    created = store.get_session("u1")["created_at"]
    assert store.get_session("u1", now=created + store.SESSION_TTL_SEC + 1) is None


def test_overlapping_active_flows_rejected(env):
    with pytest.raises(ValueError):
        store.save_flow({"keywords": "nom", "material_url": "https://x.uz"})
    store.save_flow({"keywords": "nom", "material_url": "https://x.uz", "active": False})


def test_stale_admin_save_conflicts(env):
    flow = env["flow"]
    store.save_flow({**flow, "keywords": "nom"}, flow["id"])
    with pytest.raises(store.ConflictError):
        store.save_flow({**flow, "keywords": "nom"}, flow["id"])


def test_failed_private_reply_retried_then_stops(env):
    env["ok"]["value"] = False
    assert [run(comment()) for _ in range(4)] == ["failed", "failed", "failed", "held"]
    assert store.get_session("u1") is None
    assert sum("DM YUBORILMADI" in str(n) for n in env["notes"]) == 1


def test_old_comment_and_missing_user_skipped(env):
    assert run(follow_gate.try_comment(REEL, comment_id="c9", comment_text="nom", commenter_id="u1",
                                       commenter_name="a", access_token="t",
                                       timestamp="2020-01-01T00:00:00+0000")) == "held"
    assert run(comment(user="")) is None
    assert env["sent"] == []


def test_failed_material_send_keeps_flow_retryable(env):
    env["follows"]["value"] = True
    run(comment())
    env["ok"]["value"] = False
    run(follow_gate.handle_message("u1", "tayyor", "tok"))
    assert store.get_session("u1")["state"] == "await_reply"
    env["ok"]["value"] = True
    assert run(follow_gate.handle_message("u1", "tayyor", "tok"))
    assert store.get_session("u1")["state"] == "done"


def test_old_button_does_not_hijack_other_flow(env):
    other = store.save_flow({"keywords": "logo", "material_url": "https://x.uz/l"})
    env["follows"]["value"] = True
    run(comment())
    run(follow_gate.handle_message("u1", "tayyor", "tok"))
    run(follow_gate.handle_postback("u1", f"FG1:LEAD:{env['flow']['id']}", "tok"))
    before = list(env["sent"])
    assert run(follow_gate.handle_postback("u1", f"FG1:CHECK:{other['id']}", "tok"))
    assert run(follow_gate.handle_postback("u1", f"FG1:CHECK:{env['flow']['id']}", "tok"))
    assert env["sent"] == before and store.get_session("u1")["state"] == "lead_name"


def test_phone_with_refusal_not_saved(env):
    env["follows"]["value"] = True
    run(comment())
    run(follow_gate.handle_message("u1", "tayyor", "tok"))
    run(follow_gate.handle_postback("u1", f"FG1:LEAD:{env['flow']['id']}", "tok"))
    for text in ("LUNA", "Kiyim", "+998 90 123 45 67, telefon qilmang"):
        run(follow_gate.handle_message("u1", text, "tok"))
    assert env["leads"] == [] and store.get_session("u1")["state"] == "lead_refused"


def test_stuck_lead_retried(env):
    store.set_session("u7", env["flow"]["id"], "lead_sync", {"phone": "+998901234567", "video": "SJ-05"})
    assert run(follow_gate.retry_pending_leads()) == 1
    assert env["leads"][0]["phone"] == "+998901234567"
    assert store.get_session("u7")["state"] == "lead_done"


def test_postback_then_text_in_order(env, monkeypatch):
    calls = []

    async def fake_postback(sender, payload, token):
        calls.append("postback")

    async def fake_dm(sender, text, my_id, db, mid="", ad_id="", media=None):
        calls.append("dm")

    monkeypatch.setattr(webhook_processor, "_handle_postback", fake_postback)
    monkeypatch.setattr(webhook_processor, "_handle_dm_event", fake_dm)
    payload = {"entry": [{"id": "1", "messaging": [
        {"sender": {"id": "u1"}, "postback": {"payload": "FG1:LEAD:1"}},
        {"sender": {"id": "u1"}, "message": {"text": "LUNA", "mid": "m1"}}]}]}
    run(webhook_processor.process_instagram_webhook(payload, db=object()))
    assert calls == ["postback", "dm"]


def test_old_comments_table_migrated(tmp_path, monkeypatch):
    import sqlite3
    path = tmp_path / "old.db"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE ig_flow_comments (comment_id TEXT PRIMARY KEY, flow_id INTEGER NOT NULL, "
                     "created_at REAL NOT NULL)")
        conn.execute("INSERT INTO ig_flow_comments VALUES ('c0', 1, 0)")
    monkeypatch.setenv("OISHA_IG_FLOW_DB_PATH", str(path))
    assert store.flow_stats() == {1: {"comments": 1}}
    assert store.claim_comment("c0", 1) == 0


def test_follow_prompt_does_not_repeat_after_customer_asks_something_else(env):
    run(comment())
    assert run(follow_gate.handle_message("u1", "tayyor", "tok"))
    count = len(env["sent"])
    assert not run(follow_gate.handle_message("u1", "Logo ham qilasizmi?", "tok"))
    assert len(env["sent"]) == count
    fid = env["flow"]["id"]
    assert run(follow_gate.handle_postback("u1", f"FG1:CHECK:{fid}", "tok"))
    assert len(env["sent"]) == count


@pytest.mark.parametrize("confirmation", ["tayyor", "obuna bo" + chr(39) + "ldim", "Obuna boʻldim!"])
def test_follow_confirmation_variants_still_trigger_check(env, confirmation):
    run(comment())
    assert run(follow_gate.handle_message("u1", confirmation, "tok"))
    assert store.get_session("u1")["state"] == "await_follow"
