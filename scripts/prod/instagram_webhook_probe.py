"""Instagram Direct xabari nega kelmayotganini aniqlash: faqat oʻqiydi.

Repo ochiq, shu sabab chiqishda faqat holat, sonlar va xato kodlari boʻladi:
token, identifikator, xabar matni va ism chiqarilmaydi.
"""
from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import subprocess  # nosec B404
import sys
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from src.services.core.jamoa_ritm.astra import MODEL

PATH = "/api/instagram/webhook"
BOT_KINDS = ("regular", "greeting", "marketing", "nps")
MARKERS = {
    "dm_received": "Received Instagram DM",
    "comment_received": "Received Instagram Comment",
    "secret_missing": "APP_SECRET not set",
    "signature_missing": "Signature header missing",
    "webhook_error": "[INSTAGRAM] webhook error",
    "send_failed": "send_ig_reply",
    # Ikkinchi yoʻl: amoCRM oʻzi qabul qilgan mijoz xabarini bizga ham yuboradi.
    "crm_instagram": "CRM chat message channel=instagram",
    "crm_instagram_text": "CRM chat message channel=instagram text=True",
    "crm_other": "CRM chat message channel=other",
    "crm_subscribed": "IG Direct inbound message subscription confirmed=True",
    "crm_not_subscribed": "IG Direct inbound message subscription confirmed=False",
    # Javobni yozadigan model: limiti tugasa, izoh ham, Direct ham javobsiz turadi.
    "model_ok": f"[IG-ASTRA] {MODEL} response received",
    "model_failed": f"[IG-ASTRA] {MODEL} failed",
    "claude_ok": "[IG-CLAUDE] response received",
    "claude_failed": "[IG-CLAUDE] failed",
    "claude_day_limit": "[IG-CLAUDE] daily limit reached",
    "comment_replied": "Comment reply sent successfully",
    "comment_reply_failed": "Failed to send comment reply",
    # Directʼda suhbat amoCRM orqali: javob ketdi, odamga qoldi, yetgani tasdiqlanmadi, vaqtincha yiqildi.
    "crm_answered": "[IG-CRM] answered",
    "crm_held": "[IG-CRM] held",
    "crm_unconfirmed": "[IG-CRM] unconfirmed",
    "crm_deferred": "[IG-CRM] deferred",
    "dialog_on": "[IG-SALES] astra=True ads=True comments=True dialog=True",
    # Meta suhbatni oʻqitdimi (soatiga bir marta tekshiriladi) va shu yoʻl bilan ketgan javoblar.
    "dialog_unreadable": "[IG-DM] direct readable=False",
    "dialog_readable": "[IG-DM] direct readable=True",
    "dialog_answered": "[META] Lead DM sent successfully",
}
PATTERNS = {  # qator ichida izoh raqami bor
    "private_reply_ok": r"\[META\] Private DM on comment \S+ sent successfully",
    "private_reply_failed": r"\[META\] Private DM on comment \S+ (?:failed|exception)",
}


def error_code(body: Any) -> str:
    err = body.get("error") if isinstance(body, dict) else None
    if not isinstance(err, dict):
        return "none"
    return f"{int(err.get('code') or 0)}/{int(err.get('error_subcode') or 0)}"


def subscription_lines(body: dict, host: str = "oisha.jonbranding.uz") -> list[str]:
    """Ilova darajasidagi obunalar: obyekt, faolligi, manzil bizniki ekani, maydonlar."""
    rows = [r for r in body.get("data") or [] if isinstance(r, dict)]
    out = []
    for row in rows:
        fields = sorted(str(f.get("name") if isinstance(f, dict) else f) for f in row.get("fields") or [])
        ours = str(row.get("callback_url") or "").rstrip("/") == f"https://{host}{PATH}"
        out.append(f"object={row.get('object')} active={bool(row.get('active'))} our_url={ours} fields={','.join(fields)}")
    if not any(r.get("object") == "instagram" for r in rows):
        out.append("object=instagram MISSING")
    return out


def count_markers(text: str) -> dict[str, int]:
    return {name: text.count(marker) for name, marker in MARKERS.items()} | {
        name: len(re.findall(pattern, text)) for name, pattern in PATTERNS.items()}


def count_kinds(text: str) -> dict[str, int]:
    """Meta yuborgan voqealar turi boʻyicha soni, masalan `instagram.standby.message`."""
    out: dict[str, int] = {}
    for line in text.splitlines():
        if "[META] webhook kinds" in line:
            for name, number in re.findall(r"\b([a-z_]+(?:\.[a-z_]+)+)=(\d+)", line):
                out[name] = out.get(name, 0) + int(number)
    return dict(sorted(out.items()))


def count_posts(text: str) -> dict[str, int]:
    """Webhook manziliga kelgan POST soʻrovlari, HTTP holati va manba boʻyicha."""
    out: dict[str, int] = {}
    for line in text.splitlines():
        match = re.search(rf'"POST {re.escape(PATH)}/?(?:\?\S*)? HTTP/[\d.]+" (\d{{3}})', line)
        if match:
            key = f"{'meta' if 'facebookexternalua' in line or 'Webhooks/1.0' in line else 'other'}_{match[1]}"
            out[key] = out.get(key, 0) + 1
    return out


def claude_cost(text: str) -> str:
    """Instagram javoblari kreditdan qancha olgani (1 mln token uchun kirish $4, chiqish $20)."""
    rows = re.findall(r"\[IG-CLAUDE\] response received tokens_in=(\d+) tokens_out=(\d+)", text)
    spent = sum(int(a) * 4 + int(b) * 20 for a, b in rows) / 1_000_000
    return f"answers={len(rows)} usd={spent:.2f}"


def bots_line(status: int, body: dict) -> str:
    """amoCRM botlari turi va yoqilgani boʻyicha soni, nomisiz."""
    embedded = body.get("_embedded")
    items = embedded.get("items") if isinstance(embedded, dict) else None
    rows = [b for b in items or [] if isinstance(b, dict)]
    counts: dict[str, int] = {}
    for bot in rows:
        kind = bot.get("type_functionality")
        settings = bot.get("settings")
        active = isinstance(settings, dict) and settings.get("active") is True
        key = f"{kind if kind in BOT_KINDS else 'other'}_{'on' if active else 'off'}"
        counts[key] = counts.get(key, 0) + 1
    return " ".join([str(status), f"total={len(rows)}", *(f"{k}={n}" for k, n in sorted(counts.items()))])


def hook_events(status: int, body: dict, host: str = "oisha.jonbranding.uz") -> str:
    """amoCRM bizga qaysi hodisalarni yuborishi. Manzilida kalit bor, shu sabab manzil chiqarilmaydi."""
    embedded = body.get("_embedded")
    hooks = embedded.get("webhooks") if isinstance(embedded, dict) else None
    ours = [h for h in hooks or [] if isinstance(h, dict) and urlsplit(str(h.get("destination") or "")).netloc == host]
    rows = [",".join(sorted(re.sub(r"[^a-z_]", "", str(e)) for e in h.get("settings") or []))
            + (" OFF" if h.get("disabled") else "") for h in ours]
    return " | ".join([str(status), *rows])


def crm_log(text: str, last: int = 15) -> list[str]:
    """Direct yoʻlining oxirgi yozuvlari, vaqti bilan. Jurnalda mijoz matni yoʻq, begona belgi chiqsa ham kesiladi."""
    rows = re.findall(r"^\S+T(\d\d:\d\d:\d\d)\S* .*?\[IG-CRM\] ([A-Za-z0-9 :=_.()-]{1,90})", text, re.MULTILINE)
    return [f"  {at} {row.strip()}" for at, row in rows[-last:]]


def crm_talks(path: Path, now: float) -> str:
    """Direct javoblarining holati va oxirgi 3 soatdagi xabarlar kimdanligi: faqat sonlar. Baza faqat oʻqiladi."""
    try:
        db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        try:
            states = dict(db.execute("SELECT state, COUNT(*) FROM ig_crm_answers GROUP BY state").fetchall())
            sides = dict(db.execute("SELECT side, COUNT(*) FROM ig_crm_messages WHERE at>? GROUP BY side",
                                    (int(now) - 10800,)).fetchall())
        finally:
            db.close()
    except sqlite3.Error as exc:
        return type(exc).__name__  # yoʻl hali yoqilmagan boʻlsa, jadval yoʻq
    return f"answers={states} messages_3h={sides}"


def crm_key() -> str:
    """Saqlangan kalit. Yangilanmaydi: bu yerda yangilansa, asosiy servisning kaliti bekor boʻladi."""
    if key := _env("AMOCRM_ACCESS_TOKEN"):
        return key
    try:
        saved = json.loads(Path("data/amocrm_token.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    return str(saved.get("access_token") or "") if isinstance(saved, dict) else ""


def _run(cmd: list[str]) -> str:
    try:
        done = subprocess.run(cmd, check=False, capture_output=True, text=True, timeout=60, errors="replace")  # nosec B603
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return done.stdout


def _get(path: str, token: str) -> tuple[int, dict]:
    version = os.getenv("META_GRAPH_API_VERSION", "").strip() or "v25.0"
    return _fetch(f"https://graph.facebook.com/{version}/{path}", token)


def _fetch(url: str, token: str) -> tuple[int, dict]:
    # HTTPX logs the entire request URL, including debug_token's input_token.
    http_log = logging.getLogger("httpx")
    caller = threading.get_ident()

    def other_thread(_record: logging.LogRecord) -> bool:
        return threading.get_ident() != caller

    http_log.addFilter(other_thread)
    try:
        res = httpx.get(url, timeout=20, headers={"Authorization": f"Bearer {token}"})
        body = res.json() if res.content else {}
    except (httpx.HTTPError, httpx.InvalidURL, ValueError) as exc:
        print(f"request failed: {type(exc).__name__}")
        return 0, {}
    finally:
        http_log.removeFilter(other_thread)
    return res.status_code, body if isinstance(body, dict) else {}


def _env(*names: str) -> str:
    return next((v for n in names if (v := os.getenv(n, "").strip())), "")


def main() -> int:
    from dotenv import load_dotenv

    load_dotenv(override=True)
    page_token = _env("PAGE_ACCESS_TOKEN", "META_PAGE_ACCESS_TOKEN")
    app_id, secret = _env("META_APP_ID"), _env("META_APP_SECRET")
    account = _env("INSTAGRAM_USER_ID", "META_INSTAGRAM_USER_ID", "META_INSTAGRAM_ACCOUNT_ID")
    print("autoreply_on:", _env("INSTAGRAM_DM_AUTOREPLY").lower() in ("1", "true", "on", "yes"))

    status, body = _get("debug_token?input_token=" + page_token, page_token)
    token_app = str((body.get("data") or {}).get("app_id") or "")
    print("token_check:", status, error_code(body), "same_app:", bool(app_id) and token_app == app_id)

    status, body = _get("me?fields=instagram_business_account", page_token)
    linked = str((body.get("instagram_business_account") or {}).get("id") or "")
    print("linked_account:", status, error_code(body), "matches_config:", bool(linked) and linked == account)

    if app_id and secret:
        status, body = _get(f"{app_id}/subscriptions", f"{app_id}|{secret}")
        print("app_subscriptions:", status, error_code(body))
        if status == 200:
            print("\n".join(subscription_lines(body)))
    else:
        print("app_subscriptions: META_APP_ID or META_APP_SECRET missing")

    status, body = _get("me/conversations?platform=instagram&limit=1&fields=id", page_token)
    print("read_direct:", status, error_code(body))

    crm = _env("AMOCRM_SUBDOMAIN") or "jonbranding"
    status, body = _fetch(f"https://{crm}.amocrm.ru/api/v4/bots?limit=250", crm_key())
    print("crm_bots:", bots_line(status, body))
    status, body = _fetch(f"https://{crm}.amocrm.ru/api/v4/webhooks", crm_key())
    print("crm_events:", hook_events(status, body))
    from src.services.core.chat_manager import store

    print("crm_talks:", crm_talks(store._db_path(), time.time()))
    recent = _run(["journalctl", "-u", "oisha", "--since", "3 hours ago", "--no-pager", "-o", "short-iso"])
    print("\n".join(["crm_log:", *crm_log(recent)]))

    for service in ("oisha", "oisha-os"):
        for since in ("3 hours ago", "14 days ago"):
            text = _run(["journalctl", "-u", service, "--since", since, "--no-pager", "-o", "cat"])
            print(f"journal[{service}, {since}]: lines={len(text.splitlines())}", count_markers(text), count_posts(text))
            print(f"kinds[{service}, {since}]:", count_kinds(text))
            print(f"claude[{service}, {since}]:", claude_cost(text))
    access = _run(["sudo", "-n", "sh", "-c", "cat /var/log/nginx/*access*.log"])
    print(f"nginx: lines={len(access.splitlines())}", count_posts(access))
    return 0


if __name__ == "__main__":
    sys.exit(main())
