from concurrent.futures import ThreadPoolExecutor

from src.services.core.chat_manager import store


def test_only_one_worker_can_reserve_but_later_retry_allowed(monkeypatch, tmp_path):
    monkeypatch.setenv("OISHA_CHAT_DB_PATH", str(tmp_path / "chat.db"))
    store.record_message("instagram", "u", "savol")
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: store.reserve_instagram_reply("u", "Salom!", now=1000), range(8)))
    claims = [r for r in results if r is not None]
    assert len(claims) == 1
    assert store.reserve_instagram_reply("u", "SALOM", now=1050) is None
    retry = store.reserve_instagram_reply("u", "Salom", now=1130)
    assert retry is not None
    assert store.confirm_instagram_reply("u", claims[0], now=1131) is False
    assert store.confirm_instagram_reply("u", retry, now=1131) is True
    assert store.reserve_instagram_reply("u", "salom?", now=1900) is None


def test_old_sent_history_reused_but_drafts_and_operator_are_not(monkeypatch, tmp_path):
    monkeypatch.setenv("OISHA_CHAT_DB_PATH", str(tmp_path / "chat.db"))
    for author, text in [("ai_draft", "Qoralama"), ("operator", "Qo‘lda"), ("ai", "Bir xil gap")]:
        store.record_message("instagram", "u", text, direction="out", author=author, now=1000)
    assert store.reserve_instagram_reply("u", "  BIR XIL GAP!!  ", now=1001) is None
    assert store.reserve_instagram_reply("u", "Qoralama", now=1001)
    assert store.reserve_instagram_reply("u", "Qo'lda", now=1001)
    assert store.reserve_instagram_reply("u", "Bir xil gap", now=100000)
