from scripts.crm_mirror_daily_report import format_plain

NOW = 1765862400  # 2025-12-16 05:20 UTC = 10:20 Toshkent
BASE = "https://jonbranding.amocrm.ru"


def _row(source, mirror, missing=0, stale=0, extra=0, complete=True, ids=()):
    return {"source": source, "mirror": mirror, "missing": missing, "stale": stale,
            "extra": extra, "complete": complete, "missing_ids": list(ids),
            "stale_ids": [], "extra_ids": []}


def test_all_good_is_short_and_plain():
    text = format_plain({"ok": True, "kinds": {"leads": _row(3158, 3158)},
                         "last_sync": {"state": "ready", "checked_at": NOW}}, BASE, now=NOW)
    assert "Hammasi joyida" in text
    assert "Bitimlar: 3 158 ta, bir xil" in text
    assert "16-dekabr" in text
    assert "missing" not in text and "stale" not in text


def test_gaps_show_counts_and_links():
    report = {"ok": False, "kinds": {"leads": _row(3158, 3150, missing=8, ids=(11, 12, 13, 14))},
              "last_sync": {}}
    text = format_plain(report, BASE, now=NOW)
    assert "8 tasi nusxaga hali tushmagan" in text
    assert text.count("/leads/detail/") == 3
    assert "Nusxa hali bir marta ham yangilanmagan." in text


def test_no_links_for_tasks_or_without_base():
    report = {"ok": False, "kinds": {"tasks": _row(10, 9, missing=1, ids=(5,))}}
    assert "href" not in format_plain(report, BASE, now=NOW)
    report = {"ok": False, "kinds": {"leads": _row(10, 9, missing=1, ids=(5,))}}
    assert "href" not in format_plain(report, None, now=NOW)


def test_errors_are_plain_words_without_codes():
    for error in ("account_mismatch", "mirror_not_initialized", "RuntimeError: boom"):
        text = format_plain({"ok": False, "error": error, "kinds": {}}, BASE, now=NOW)
        assert error not in text
    row = {"error": "IncompleteScan", "complete": False}
    text = format_plain({"ok": False, "kinds": {"contacts": row}}, BASE, now=NOW)
    assert "IncompleteScan" not in text and "javob bermadi" in text


def test_failed_sync_is_not_shown_as_update():
    report = {"ok": True, "kinds": {"leads": _row(3158, 3158)},
              "last_sync": {"state": "unavailable", "error": "TimeoutError", "checked_at": NOW}}
    text = format_plain(report, BASE, now=NOW)
    assert "Hammasi joyida" not in text
    assert "Oxirgi yangilanish" not in text
    assert "Oxirgi urinish: 16-dekabr, 10:20" in text
    assert "nusxa yangilanmadi" in text
    assert "TimeoutError" not in text


def test_partial_sync_is_flagged():
    report = {"ok": True, "kinds": {"leads": _row(3158, 3158)},
              "last_sync": {"state": "partial", "checked_at": NOW}}
    text = format_plain(report, BASE, now=NOW)
    assert "Hammasi joyida" not in text
    assert "qisman" in text
