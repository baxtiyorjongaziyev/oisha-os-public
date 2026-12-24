"""Trial reels hisoboti oddiy tilda va havolalar bilan chiqishini tekshiradi."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "reels_trial_insights.py"


@pytest.fixture(scope="module")
def rt():
    spec = importlib.util.spec_from_file_location("reels_trial_insights", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _rec(sc, ts, window, views, reach, avg_ms, saved=0, shares=0, permalink=None):
    rec = {"shortcode": sc, "timestamp": ts, "snapshots": {window: {
        "views": views, "reach": reach, "ig_reels_avg_watch_time": avg_ms, "saved": saved, "shares": shares}}}
    if permalink:
        rec["permalink"] = permalink
    return rec


@pytest.fixture()
def media():
    return {
        "1": _rec("AAA1", "2026-12-10T10:00:00+0000", "72", 940, 875, 4400, 2, 1),
        "2": _rec("BBB2", "2026-12-10T11:00:00+0000", "72", 417, 336, 10700, 1, 0),
        "3": _rec("CCC3", "2026-12-10T12:00:00+0000", "72", 120, 115, 6500),
        "4": _rec("Dg5DqrtNVan", "2026-12-13T10:00:00+0000", "24", 155, 134, 22400, 0, 2),
        "5": _rec("Dg5EwOJtPtW", "2026-12-13T11:00:00+0000", "24", 149, 133, 14100),
        "6": _rec("Dg5GFKQOsk3", "2026-12-13T12:00:00+0000", "24", 159, 147, 18500, 1, 0),
    }


@pytest.fixture()
def groups():
    return [
        {"name": "SJ-05 Logo patenti", "ids": ["1", "2", "3"], "labels": {"AAA1": "A", "BBB2": "B", "CCC3": "C"}},
        {"name": "Oʻzbek zavodining nomini Qozogʻistonda sotuvchi oʻz nomiga roʻyxatdan oʻtkazib olgan voqea",
         "ids": ["4", "5", "6"], "labels": {}},
    ]


def test_report_is_plain_and_linked(rt, media, groups):
    text = "\n".join(rt.build_report(groups, media))
    print(text)
    for jargon in ("reach", "shovqin", "SJ-05", "views", "Qoida:", "72h", "24h"):
        assert jargon not in text
    assert "1. Logo patenti" in text
    assert "🏆 B yutdi: odamlar uni oʻrtacha 11 soniya koʻrdi" in text
    assert '<a href="https://www.instagram.com/reel/BBB2/">B-video</a>' in text
    assert '<a href="https://www.instagram.com/reel/Dg5DqrtNVan/">A-video</a>' in text
    assert "A-videoni atigi 134 kishi koʻrdi" in text
    assert "300 kishidan oshgach" in text
    assert "3 kun oʻtgandagi natija" in text


def test_permalink_preferred(rt):
    rec = {"shortcode": "X1", "permalink": "https://www.instagram.com/reel/X1/?a=1"}
    assert rt.reel_url(rec) == rec["permalink"]


def test_clean_title(rt):
    assert rt.clean_title("SJ-05 Logo patenti") == "Logo patenti"
    assert rt.clean_title("Logo patenti") == "Logo patenti"
    long = rt.clean_title("soʻz " * 30)
    assert long.endswith("…") and len(long) <= 71


def test_reach_tiebreak_and_early(rt):
    m = [{"label": "A", "snap": "24h", "avg_s": 10.0, "reach": 400},
         {"label": "B", "snap": "24h", "avg_s": 9.5, "reach": 900}]
    w, r, top = rt.pick_winner(m)
    assert (w, r) == ("B", "reach")
    assert "koʻproq odam koʻrdi (900 kishi)" in rt.plain_verdict(w, r, top)
    early = [{"label": "A", "snap": "24h", "avg_s": 5, "reach": 500},
             {"label": "B", "snap": None, "avg_s": 0, "reach": 0}]
    assert rt.pick_winner(early)[:2] == (None, "early")
    noisy = [{"label": "A", "snap": "24h", "avg_s": 20, "reach": 200},
             {"label": "B", "snap": "24h", "avg_s": 5, "reach": 800}]
    w, r, top = rt.pick_winner(noisy)
    assert (w, r) == (None, "noise")
    assert "A-videoni atigi 200 kishi" in rt.plain_verdict(w, r, top)


def test_long_report_splits_between_groups(rt, media, groups):
    many = groups * 30
    msgs = rt.build_report(many, media)
    assert len(msgs) > 1
    for msg in msgs:
        assert len(msg) <= 3900
        assert msg.count("<a ") == msg.count("</a>")


def test_manual_labels_not_reused(rt):
    media = {"1": _rec("S1", "2026-12-10T10:00:00+0000", "24", 500, 500, 10000),
             "2": _rec("S2", "2026-12-10T11:00:00+0000", "24", 500, 500, 5000)}
    g = {"name": "x", "ids": ["1", "2"], "labels": {"S1": "B"}}
    labels = [m["label"] for m in rt.group_members(g, media)]
    assert labels == ["B", "A"]
    assert rt.fmt_group(g, media).count("🏆") == 2  # xulosa gapi + bitta video


def test_huge_group_split_between_videos(rt):
    media = {str(i): _rec(f"SC{i:03d}", f"2026-12-10T10:{i % 60:02d}:00+0000", "24", 500, 500, 1000 + i)
             for i in range(120)}
    g = {"name": "Katta guruh", "ids": list(media), "labels": {}}
    msgs = rt.build_report([g], media)
    assert len(msgs) > 1
    for msg in msgs:
        assert len(msg) <= 3900
        assert msg.count("<a ") == msg.count("</a>")
    assert len({m["label"] for m in rt.group_members(g, media)}) == 120
