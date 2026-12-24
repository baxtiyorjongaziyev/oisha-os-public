"""amoCRM nusxasi kunlik hisoboti: egasiga Telegram (faqat oʻqiydi).

Har kuni ertalab amoCRM va Oisha nusxasini solishtiradi va oddiy tilda
qisqa xabar yuboradi: hammasi joyidami, nechta yozuv nusxaga tushmagan,
misollar havolasi bilan. amoCRMʼga ham, nusxaga ham hech narsa yozmaydi.

Muhit: BOT_TOKEN, CRM_MIRROR_REPORT_CHAT_ID (boʻlmasa OWNER_ID).
  python scripts/crm_mirror_daily_report.py            # yuboradi
  python scripts/crm_mirror_daily_report.py --dry-run  # faqat chiqaradi
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time
from html import escape
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.crm_mirror_reconcile import _run  # noqa: E402
from src.services.core.crm.parallel import reconcile  # noqa: E402

MONTHS = ("yanvar", "fevral", "mart", "aprel", "may", "iyun", "iyul",
          "avgust", "sentabr", "oktabr", "noyabr", "dekabr")
NAMES = {
    "pipelines": "Voronkalar",
    "users": "Xodimlar",
    "leads": "Bitimlar",
    "contacts": "Kontaktlar",
    "tasks": "Vazifalar",
    "companies": "Kompaniyalar",
    "notes": "Izoh va qoʻngʻiroqlar",
}
LINK_PATHS = {"leads": "/leads/detail/", "contacts": "/contacts/detail/",
              "companies": "/companies/detail/"}
ERRORS = {
    "account_mismatch": "Nusxa boshqa amoCRM hisobidan olingan, solishtirib boʻlmadi.",
    "mirror_not_initialized": "Nusxa hali yaratilmagan, solishtiradigan narsa yoʻq.",
    "amocrm_http_429": "amoCRM soʻrovlar sonini vaqtincha chekladi. Tekshiruv toʻxtadi.",
    "report_time_limit": "Tekshiruv uchun ajratilgan vaqt tugadi.",
}
MAX_LINKS = 3


def _num(value: int) -> str:
    return f"{value:,}".replace(",", " ")


def _tashkent(ts: int) -> time.struct_time:
    return time.gmtime(ts + 5 * 3600)


def _day(ts: int) -> str:
    t = _tashkent(ts)
    return f"{t.tm_mday}-{MONTHS[t.tm_mon - 1]}"


def _links(kind: str, row: dict, base: str | None) -> str:
    path = LINK_PATHS.get(kind)
    if not base or not path:
        return ""
    ids = ((row.get("missing_ids") or []) + (row.get("stale_ids") or [])
           + (row.get("mirror_newer_ids") or []))
    links = [f'<a href="{escape(base + path + str(i))}">{i}</a>' for i in ids[:MAX_LINKS]]
    return ("   Misollar: " + ", ".join(links)) if links else ""


def _kind_lines(kind: str, row: dict, base: str | None) -> list[str]:
    name = NAMES.get(kind, kind)
    if "error" in row:
        if row["error"] in ("amocrm_http_429", "report_time_limit"):
            return [f"• {name} toʻliq tekshirilmadi. {ERRORS[row['error']]}"]
        if row.get("stage") == "mirror":
            return [f"• {name} boʻyicha Oisha nusxasini tekshirib boʻlmadi."]
        if row.get("stage") == "invalid_source":
            return [f"• {name} boʻyicha amoCRM javobida notoʻgʻri yoki takroriy yozuv bor. Solishtirilmadi."]
        return [f"• {name}: amoCRM javob bermadi, bugun tekshirilmadi."]
    if row.get("empty_source"):
        return [f"• {name}: amoCRMʼdan oʻqib boʻlmadi (boʻsh javob keldi), "
                f"nusxada {_num(row['mirror'])} ta. Bugun solishtirilmadi."]
    if not row.get("complete"):
        return [f"• {name} boʻyicha amoCRM toʻliq oʻqilmadi. Farqni aniqlab boʻlmadi."]
    gaps = row["missing"] + row["stale"] + row["extra"] + row.get("mirror_newer", 0)
    if not gaps:
        return [f"• {name}: {_num(row['source'])} ta, bir xil ✅"]
    lines = [f"• {name}: amoCRMʼda {_num(row['source'])} ta, nusxada {_num(row['mirror'])} ta"]
    if row["missing"]:
        lines.append(f"   – {_num(row['missing'])} tasi nusxaga hali tushmagan")
    older, same, untimed = reconcile.stale_breakdown(row)
    if older:
        lines.append(f"   – {_num(older)} tasi nusxada eski holatda")
    if same:
        lines.append(f"   – {_num(same)} tasining yangilanish vaqti teng, mazmuni farq qiladi")
    if untimed:
        lines.append(f"   – {_num(untimed)} tasining vaqtini tasdiqlab boʻlmadi, mazmuni farq qiladi")
    if row.get("mirror_newer"):
        lines.append(f"   – {_num(row['mirror_newer'])} tasi Oishada yangiroq. Qayta tekshirish kerak.")
    if row["extra"]:
        lines.append(f"   – {_num(row['extra'])} tasi amoCRMʼda yoʻq (oʻchirilgan boʻlishi mumkin)")
    link = _links(kind, row, base)
    if link:
        lines.append(link)
    return lines


def format_plain(report: dict, source_url: str | None = None,
                 now: int | None = None) -> str:
    now = int(now or report.get("checked_at") or time.time())
    lines = [f"<b>Oisha CRM nusxasi, {_day(now)}</b>"]
    error = report.get("error")
    if error:
        lines.append(ERRORS.get(error, "Bugun tekshirib boʻlmadi: amoCRM yoki baza javob bermadi. "
                                       "Ertaga yana tekshiraman."))
        return "\n".join(lines)
    sync = report.get("last_sync") or {}
    sync_state = sync.get("state")
    sync_failed = bool(sync.get("checked_at")) and sync_state not in (None, "ready")
    if any(not row.get("complete") for row in report.get("kinds", {}).values()):
        lines.append("Solishtirish toʻliq yakunlanmadi. Natijalar qisman.")
    elif not report.get("ok"):
        lines.append("Solishtirishda farq topildi. amoCRM hali ham asosiy tizim.")
    elif sync_failed:
        lines.append("Tekshirilgan yozuvlar mos. Oxirgi sinxronlash yakunlanmadi.")
    else:
        lines.append("Hammasi joyida ✅ Nusxa amoCRM bilan bir xil.")
    for kind, row in report.get("kinds", {}).items():
        lines.extend(_kind_lines(kind, row, source_url))
    lines.append(_sync_line(sync))
    return "\n".join(lines)


def _sync_line(sync: dict) -> str:
    if not sync.get("checked_at"):
        return "Nusxa hali bir marta ham yangilanmagan."
    at = int(sync["checked_at"])
    t = _tashkent(at)
    when = f"{_day(at)}, {t.tm_hour:02d}:{t.tm_min:02d}"
    state = sync.get("state")
    if state in (None, "ready"):
        return f"Oxirgi yangilanish: {when}"
    if state == "partial":
        return f"Oxirgi urinish: {when}. Nusxa faqat qisman yangilandi ❗"
    return f"Oxirgi urinish: {when}. amoCRM javob bermadi, nusxa yangilanmadi ❗"


def send(text: str) -> None:
    token = os.environ["BOT_TOKEN"]
    chat = os.environ.get("CRM_MIRROR_REPORT_CHAT_ID") or os.environ["OWNER_ID"]
    payload = {"chat_id": chat, "text": text, "parse_mode": "HTML",
               "disable_web_page_preview": True}
    for attempt in range(3):
        try:
            resp = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                                 json=payload, timeout=30)
            if resp.status_code == 200:
                return
            if resp.status_code not in (429, 500, 502, 503, 504):
                break
        except requests.RequestException:
            pass
        time.sleep(2 * (attempt + 1))
    raise RuntimeError("Telegram sendMessage failed")


async def _source_url():
    from src.services.core.crm.parallel.storage import open_store
    try:
        account = await open_store().meta("account") or {}
    except Exception:
        return None
    return account.get("source_url")


async def _collect():
    report = await _run(list(reconcile.KINDS))
    return report, await _source_url()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    try:
        report, base = asyncio.run(_collect())
    except Exception:
        report, base = {"ok": False, "error": "unavailable", "kinds": {}}, None
    text = format_plain(report, base)
    if args.dry_run:
        print(text)
        return 0
    send(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
