#!/usr/bin/env python3
"""Instagram Trial reels insights: 24h/72h snapshot + A/B/C gʻolib tavsiyasi.

Har kuni systemd timer (oisha-reels-insights.timer) ishga tushiradi.
1. /{ig_user}/media dan reels roʻyxati.
2. 24 va 72 soatdan oshgan reelsga bir martalik snapshot:
   views, reach, saved, shares, total_interactions,
   ig_reels_avg_watch_time, ig_reels_video_view_total_time.
3. Bir rubrikaning variantlari (caption birinchi qatori bir xil, yoki
   data/reels_groups.json dagi shortcode roʻyxati) guruhlanadi:
   - avg watch time boʻyicha;
   - farq <10% boʻlsa reach boʻyicha;
   - gʻolib reach <300 boʻlsa - shovqin, gʻolib yoʻq.
4. Ownerʼga Telegram hisobot (BOT_TOKEN -> OWNER_ID).

Saqlash: data/reels_insights.json. Token hech qayerga yozilmaydi.
Env: META_PAGE_ACCESS_TOKEN, META_INSTAGRAM_USER_ID, META_GRAPH_API_VERSION,
     BOT_TOKEN, OWNER_ID (yoki REELS_REPORT_CHAT_ID).
Flag: --dry-run (Telegramʼga yubormaydi), --all (yangi snapshot boʻlmasa ham hisobot).
"""
from __future__ import annotations

import argparse
import html
import json
import logging
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
STORE = ROOT / "data" / "reels_insights.json"
GROUPS_FILE = ROOT / "data" / "reels_groups.json"
METRICS = "views,reach,saved,shares,total_interactions,ig_reels_avg_watch_time,ig_reels_video_view_total_time"
WINDOWS = (24, 72)
MAX_AGE_H = 14 * 24
NOISE_REACH = 300
CLOSE_RATIO = 0.10

log = logging.getLogger("reels_insights")


def graph(path: str, params: dict) -> dict:
    ver = os.environ.get("META_GRAPH_API_VERSION", "v25.0")
    params = {**params, "access_token": os.environ["META_PAGE_ACCESS_TOKEN"]}
    for attempt in range(3):
        try:
            r = requests.get(f"https://graph.facebook.com/{ver}/{path}", params=params, timeout=30)
            data = r.json()
        except (requests.RequestException, ValueError) as exc:
            err = type(exc).__name__
        else:
            if "error" not in data:
                return data
            err = data["error"].get("message", "unknown")
        time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"Graph {path.split('/')[-1]}: {err}")


def list_reels() -> list[dict]:
    out, params = [], {"fields": "id,shortcode,timestamp,media_product_type,caption,permalink", "limit": 50}
    path = f"{os.environ['META_INSTAGRAM_USER_ID']}/media"
    now = datetime.now(timezone.utc)
    while True:
        data = graph(path, params)
        stop = False
        for m in data.get("data", []):
            ts = datetime.strptime(m["timestamp"], "%Y-%m-%dT%H:%M:%S%z")
            age = (now - ts).total_seconds() / 3600
            if age > MAX_AGE_H:
                stop = True
                break
            if m.get("media_product_type") == "REELS":
                m["age_h"] = age
                out.append(m)
        after = data.get("paging", {}).get("cursors", {}).get("after")
        if stop or not after or not data.get("paging", {}).get("next"):
            return out
        params = {**params, "after": after}


def fetch_insights(media_id: str) -> dict:
    data = graph(f"{media_id}/insights", {"metric": METRICS})
    vals = {}
    for item in data.get("data", []):
        v = item.get("values") or [{}]
        vals[item["name"]] = v[0].get("value", 0)
    return vals


def load_store() -> dict:
    if STORE.exists():
        return json.loads(STORE.read_text(encoding="utf-8"))
    return {"media": {}}


def save_store(store: dict) -> None:
    tmp = STORE.with_suffix(".tmp")
    tmp.write_text(json.dumps(store, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(STORE)


def caption_key(caption: str) -> str:
    first = (caption or "").strip().split("\n", 1)[0]
    return re.sub(r"\s+", " ", first).strip().lower()[:120]


def load_manual_groups() -> list[dict]:
    if GROUPS_FILE.exists():
        return json.loads(GROUPS_FILE.read_text(encoding="utf-8")).get("groups", [])
    return []


def latest(rec: dict) -> tuple[str, dict] | None:
    snaps = rec.get("snapshots", {})
    for w in sorted(snaps, key=int, reverse=True):
        return f"{w}h", snaps[w]
    return None


def pick_winner(members: list[dict]) -> tuple[str | None, str, dict | None]:
    """members: [{label, avg_s, reach, ...}] -> (winner_label|None, sabab kodi, yetakchi).

    Sabab kodi: "watch" | "reach" | "noise" | "early". Matnga plain_verdict() aylantiradi.
    """
    rated = [m for m in members if m["snap"]]
    if len(rated) < 2:
        return None, "early", None
    rated.sort(key=lambda m: m["avg_s"], reverse=True)
    top, second = rated[0], rated[1]
    if top["avg_s"] > 0 and (top["avg_s"] - second["avg_s"]) / top["avg_s"] < CLOSE_RATIO:
        close = [m for m in rated if top["avg_s"] > 0 and (top["avg_s"] - m["avg_s"]) / top["avg_s"] < CLOSE_RATIO]
        top = max(close, key=lambda m: m["reach"])
        reason = "reach"
    else:
        reason = "watch"
    if top["reach"] < NOISE_REACH:
        return None, "noise", top
    return top["label"], reason, top


def secs(value: float) -> str:
    """4.4 -> "4", 10.7 -> "11" (soniya, butun)."""
    return str(max(0, int(value + 0.5)))


def plain_verdict(winner: str | None, reason: str, top: dict | None) -> str:
    """Bitta oddiy gap: kim yutdi va nima uchun (yoki nega hali erta)."""
    if reason == "early" or top is None:
        return "⏳ Hali erta: kamida 2 ta video 1 kundan oshishi kerak. Keyingi hisobotda aytaman."
    if reason == "noise":
        return (f"⏳ Hali erta: eng uzoq tomosha qilingan {top['label']}-videoni atigi {top['reach']} kishi koʻrdi. "
                f"{NOISE_REACH} kishidan oshgach, qaysi biri yaxshi ekanini aytaman.")
    if reason == "reach":
        return (f"🏆 {winner} yutdi: tomosha vaqti deyarli bir xil, lekin uni koʻproq odam koʻrdi "
                f"({top['reach']} kishi).")
    return (f"🏆 {winner} yutdi: odamlar uni oʻrtacha {secs(top['avg_s'])} soniya koʻrdi, "
            "qolganlaridan uzoqroq.")


def build_groups(store: dict) -> list[dict]:
    media = store["media"]
    by_sc = {r["shortcode"]: mid for mid, r in media.items()}
    groups, used = [], set()
    for g in load_manual_groups():
        ids = [by_sc[sc] for sc in g.get("shortcodes", []) if sc in by_sc]
        if len(ids) >= 2:
            groups.append({"name": g.get("name") or ids[0], "ids": ids, "labels": g.get("labels", {})})
            used.update(ids)
    auto: dict[str, list[str]] = {}
    for mid, r in media.items():
        if mid not in used and r.get("caption_key"):
            auto.setdefault(r["caption_key"], []).append(mid)
    for key, ids in auto.items():
        if len(ids) >= 2:
            groups.append({"name": media[ids[0]]["caption_first"], "ids": ids, "labels": {}})
    return groups


CODE_PREFIX = re.compile(r"^\s*[A-Za-z]{1,4}[-_]?\d{1,4}\b[\s.:\-\u2013\u2014]*")
WINDOW_TEXT = {"24h": "1 kun", "72h": "3 kun"}


def clean_title(name: str, limit: int = 70) -> str:
    """Ichki kodni olib tashlaydi ("SJ-05 Logo patenti" -> "Logo patenti") va soʻz chegarasida qisqartiradi."""
    title = CODE_PREFIX.sub("", (name or "").strip()) or (name or "").strip()
    if len(title) <= limit:
        return title
    cut = title[:limit].rsplit(" ", 1)[0].rstrip(" ,.;:-")
    return (cut or title[:limit]) + "…"


def reel_url(rec: dict) -> str:
    return rec.get("permalink") or f"https://www.instagram.com/reel/{rec['shortcode']}/"


def member_line(m: dict, winner: str | None, mixed: bool) -> str:
    link = f'<a href="{html.escape(m["url"], quote=True)}">{html.escape(m["label"])}-video</a>'
    if not m["snap"]:
        return f"• {link}: hali 1 kun boʻlmadi ({m['age_h']:.0f} soat oʻtdi)"
    parts = [f"{m['reach']} kishi koʻrdi", f"oʻrtacha {secs(m['avg_s'])} soniya tomosha qilishdi"]
    if m["saved"]:
        parts.append(f"{m['saved']} kishi saqladi")
    if m["shares"]:
        parts.append(f"{m['shares']} kishi ulashdi")
    when = f" ({WINDOW_TEXT.get(m['snap'], m['snap'])} oʻtgach)" if mixed else ""
    mark = " 🏆" if m["label"] == winner else ""
    return f"• {link}{mark}: " + ", ".join(parts) + when


def group_members(g: dict, media: dict) -> list[dict]:
    members = []
    ordered = sorted(g["ids"], key=lambda i: media[i]["timestamp"])
    taken = {g["labels"][media[i]["shortcode"]] for i in ordered if g["labels"].get(media[i]["shortcode"])}
    spare = (f"{chr(ord('A') + k % 26)}{k // 26 or ''}" for k in range(10_000))
    for mid in ordered:
        r = media[mid]
        lab = g["labels"].get(r["shortcode"])
        if not lab:
            lab = next(x for x in spare if x not in taken)
            taken.add(lab)
        base = {"label": lab, "url": reel_url(r), "snap": None, "avg_s": 0, "reach": 0, "views": 0,
                "saved": 0, "shares": 0, "age_h": r.get("age_h", 0)}
        snap = latest(r)
        if snap:
            w, s = snap
            base.update(snap=w, avg_s=(s.get("ig_reels_avg_watch_time") or 0) / 1000, reach=s.get("reach", 0),
                        views=s.get("views", 0), saved=s.get("saved", 0), shares=s.get("shares", 0))
        members.append(base)
    return members


def fmt_group(g: dict, media: dict, num: int = 1) -> str:
    members = group_members(g, media)
    winner, reason, top = pick_winner(members)
    windows = {m["snap"] for m in members if m["snap"]}
    mixed = len(windows) > 1
    head = f"<b>{num}. {html.escape(clean_title(g['name']), quote=False)}</b>"
    if len(windows) == 1:
        head += f" — {WINDOW_TEXT.get(next(iter(windows)), '')} oʻtgandagi natija"
    lines = [head, html.escape(plain_verdict(winner, reason, top), quote=False)]
    lines += [member_line(m, winner, mixed) for m in members]
    return "\n".join(lines)


FOOTER = ("Qanday tanlayman: qaysi videoni odamlar uzoqroq tomosha qilgan boʻlsa, oʻsha yutadi. "
          "Vaqt deyarli teng boʻlsa, koʻproq odam koʻrgani yutadi. "
          f"{NOISE_REACH} kishidan kam koʻrgan boʻlsa, hali xulosa qilmayman.")


MSG_LIMIT = 3900


def split_block(block: str, limit: int = MSG_LIMIT) -> list[str]:
    """Juda uzun guruhni videolar orasidan boʻladi, sarlavha va xulosa har boʻlakda takrorlanadi."""
    if len(block) <= limit:
        return [block]
    lines = block.split("\n")
    head, rest = "\n".join(lines[:2]), lines[2:]
    parts, cur = [], head
    for line in rest:
        if len(cur) + len(line) + 1 > limit:
            parts.append(cur)
            cur = head
        cur += "\n" + line
    parts.append(cur)
    return parts


def build_report(groups: list[dict], media: dict) -> list[str]:
    """Telegram xabarlari roʻyxati; har biri ≤3900 belgi, video qatori oʻrtasidan boʻlinmaydi."""
    blocks = [part for i, g in enumerate(groups, 1) for part in split_block(fmt_group(g, media, i))]
    blocks.append(html.escape(FOOTER, quote=False))
    msgs, cur = [], "<b>📊 Sinov reelslari: qaysi video yaxshiroq?</b>"
    for b in blocks:
        if len(cur) + len(b) + 2 > MSG_LIMIT:
            msgs.append(cur)
            cur = b
        else:
            cur += "\n\n" + b
    msgs.append(cur)
    return msgs


def send_telegram(text: str) -> None:
    token = os.environ["BOT_TOKEN"]
    chat = os.environ.get("REELS_REPORT_CHAT_ID") or os.environ["OWNER_ID"]
    r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                      json={"chat_id": chat, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True},
                      timeout=30)
    if not r.ok:
        raise RuntimeError(f"Telegram sendMessage {r.status_code}: {r.json().get('description')}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--all", action="store_true")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    store = load_store()
    media = store["media"]
    touched: set[str] = set()
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for m in list_reels():
        rec = media.setdefault(m["id"], {"shortcode": m["shortcode"], "timestamp": m["timestamp"], "snapshots": {}})
        rec["caption_key"] = caption_key(m.get("caption", ""))
        rec["caption_first"] = (m.get("caption") or "").strip().split("\n", 1)[0]
        if m.get("permalink"):
            rec["permalink"] = m["permalink"]
        rec["age_h"] = round(m["age_h"], 1)
        reached = [w for w in WINDOWS if m["age_h"] >= w]
        if reached and str(reached[-1]) not in rec["snapshots"]:
            w = reached[-1]  # eng katta oʻtilgan oyna; oʻtkazib yuborilgan kichigi qayta tiklanmaydi
            vals = fetch_insights(m["id"])
            vals["fetched_at"] = now_iso
            rec["snapshots"][str(w)] = vals
            touched.add(m["id"])
            log.info("snapshot %s %sh views=%s", m["shortcode"], w, vals.get("views"))
    save_store(store)

    groups = [g for g in build_groups(store)
              if args.all or touched.intersection(g["ids"])]
    if not groups:
        log.info("yangi snapshot yoʻq, hisobot yuborilmaydi")
        return 0
    messages = build_report(groups, media)
    if args.dry_run:
        print("\n\n---\n\n".join(messages))
    else:
        for text in messages:
            send_telegram(text)
        log.info("hisobot yuborildi: %d guruh", len(groups))
    return 0


if __name__ == "__main__":
    sys.exit(main())
