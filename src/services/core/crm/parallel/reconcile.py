"""amoCRM va Oisha nusxasidagi yozuvlarni oʻzgartirmasdan solishtiradi.

Vaqt belgisi teng yoki mavjud boʻlmagan yozuvlarda mazmun ham tekshiriladi.
Texnik _links manzillari solishtirilmaydi. Mijozga bogʻlanishlar saqlanadi.
stale jami ichida same_timestamp va untimed_difference alohida sanaladi.
Nusxa yangiroq boʻlsa, solishtirishni takrorlash kerak.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
from typing import Any

import requests

from .remote import CONTACT_OVERLAP_SECONDS, RemoteUnavailable

KINDS = ("pipelines", "users", "leads", "contacts", "tasks", "companies", "notes")
LABELS = {
    "pipelines": "Voronkalar",
    "users": "Xodimlar",
    "leads": "Bitimlar",
    "contacts": "Kontaktlar",
    "tasks": "Vazifalar",
    "companies": "Kompaniyalar",
    "notes": "Izoh va qoʻngʻiroqlar",
}
SAMPLE = 20


class IncompleteScan(RuntimeError):
    """amoCRM javobi kutilgan shaklda emas: natijaga ishonib boʻlmaydi."""


def _stamp(item: dict) -> int:
    value = item.get("updated_at")
    return value if type(value) is int and value > 0 else 0


def _content(value):
    """Exclude pagination-dependent HAL links, including those on embedded records."""
    if isinstance(value, dict):
        return {k: _content(v) for k, v in value.items() if k != "_links"}
    if isinstance(value, list):
        return [_content(v) for v in value]
    return value


def _digest(item: dict, kind: str) -> str:
    body = _content(item)
    if kind == "leads":
        # Sync.pull persists the two optional RemoteLead defaults on every lead.
        body.setdefault("price", None)
        body.setdefault("is_deleted", False)
    raw = json.dumps(body, sort_keys=True, ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def _entry(item: Any, kind: str) -> tuple[int, int, str]:
    if not isinstance(item, dict):
        raise IncompleteScan("invalid_row")
    entity_id = item.get("id")
    if type(entity_id) is not int or entity_id <= 0:
        raise IncompleteScan("invalid_id")
    return entity_id, _stamp(item), _digest(item, kind)


TRANSIENT_ERRORS = {"amocrm_http_500", "amocrm_http_502", "amocrm_http_503", "amocrm_http_504",
              "network_timeout", "network_connection"}
SAFE_REMOTE_ERRORS = TRANSIENT_ERRORS | {"amocrm_http_401", "amocrm_http_403", "amocrm_http_429",
                             "amocrm_invalid_collection", "amocrm_invalid_response", "report_time_limit"}


def error_code(exc: Exception) -> str:
    """Keep response bodies, credentials and request URLs out of diagnostics."""
    if isinstance(exc, RemoteUnavailable):
        if str(exc) in SAFE_REMOTE_ERRORS:
            return str(exc)
        if str(exc) == "amocrm_request_failed":
            cause = exc.__cause__
            if isinstance(cause, requests.Timeout):
                return "network_timeout"
            if isinstance(cause, requests.ConnectionError) and not isinstance(cause, requests.exceptions.SSLError):
                return "network_connection"
    return type(exc).__name__


async def remote_index(remote, kind: str, *, max_pages: int = 400,
                       clock=time.time) -> tuple[dict[int, tuple[int, str]], bool]:
    """amoCRMʼdagi barcha yozuvlar: ``{id: (updated_at, digest)}`` va toʻliq oʻqildimi.

    Shakli notoʻgʻri qator jim tashlab yuborilmaydi: ``IncompleteScan``.
    """
    index: dict[int, tuple[int, str]] = {}
    end = int(clock())
    retried = False
    for page in range(1, max_pages + 1):
        try:
            rows, more = await remote.page(kind, page, 0, end)
        except RemoteUnavailable as exc:
            # One extra GET per collection, keeping the original scan boundary.
            if retried or error_code(exc) not in TRANSIENT_ERRORS:
                raise
            retried = True
            await asyncio.sleep(1)
            rows, more = await remote.page(kind, page, 0, end)
        if not isinstance(rows, list):
            raise IncompleteScan("invalid_collection")
        for item in rows:
            entity_id, stamp, digest = _entry(item, kind)
            if entity_id in index:
                raise IncompleteScan("duplicate_page_id")
            index[entity_id] = (stamp, digest)
        if not more:
            return index, True
        if not rows:
            return index, False
    return index, False


async def mirror_index(store, kind: str) -> dict[int, tuple[int, str]]:
    rows = await store.sql(
        "SELECT id, payload FROM parallel_crm_entities WHERE kind=? "
        "AND COALESCE(json_extract(payload,'$.is_deleted'),0)=0", [kind],
    )
    index = {}
    for row in rows:
        item = json.loads(row["payload"])
        entity_id, stamp, digest = _entry(item, kind)
        if entity_id != row["id"] or entity_id in index:
            raise IncompleteScan("mirror_identity_mismatch")
        index[entity_id] = (stamp, digest)
    return index


def _is_stale(source: tuple[int, str], mirror: tuple[int, str]) -> bool:
    if mirror[0] < source[0]:
        return True
    return (source[0] == 0 or source[0] == mirror[0]) and mirror[1] != source[1]


def compare(source: dict, mirror: dict, *, cursor: int | None = None) -> dict[str, Any]:
    missing = sorted(set(source) - set(mirror))
    extra = sorted(set(mirror) - set(source))
    common = set(source) & set(mirror)
    stale = sorted(i for i in common if _is_stale(source[i], mirror[i]))
    newer = sorted(i for i in common if 0 < source[i][0] < mirror[i][0])
    result = {
        "source": len(source), "mirror": len(mirror),
        "missing": len(missing), "stale": len(stale), "extra": len(extra),
        "missing_ids": missing[:SAMPLE], "stale_ids": stale[:SAMPLE],
        "extra_ids": extra[:SAMPLE],
        "same_timestamp": sum(0 < source[i][0] == mirror[i][0] for i in stale),
        "untimed_difference": sum(0 in (source[i][0], mirror[i][0]) for i in stale),
        "mirror_newer": len(newer), "mirror_newer_ids": newer[:SAMPLE],
    }
    if cursor is not None and stale:
        result["stale_after_cursor"] = sum(source[i][0] > cursor for i in stale)
    return result


def stale_breakdown(row):
    """The old total includes content-only differences. Never count them twice."""
    same = row.get("same_timestamp", 0)
    untimed = row.get("untimed_difference", 0)
    return row["stale"] - same - untimed, same, untimed


def validate_kinds(kinds) -> list[str]:
    kinds = list(kinds)
    unknown = [k for k in kinds if k not in KINDS]
    if not kinds or unknown:
        raise ValueError("unknown_kinds: " + ",".join(unknown) if unknown else "empty_kinds")
    return kinds


async def check_account(store, remote) -> str | None:
    """Nusxa aynan shu amoCRM hisobidan olinganini tekshirish."""
    bound = await store.meta("account")
    if not bound:
        return None
    account = await remote.account()
    if account.get("id") != bound.get("id"):
        return "account_mismatch"
    return None


async def reconcile(store, remote, *, kinds=KINDS, max_pages: int = 400,
                    clock=time.time) -> dict[str, Any]:
    kinds = validate_kinds(kinds)
    result: dict[str, Any] = {"checked_at": int(clock()), "kinds": {}}
    problem = await check_account(store, remote)
    if problem:
        result.update(ok=False, error=problem, last_sync=await store.meta("sync"))
        return result
    for kind in kinds:
        try:
            source, complete = await remote_index(remote, kind, max_pages=max_pages,
                                                  clock=clock)
        except Exception as exc:
            stage = "invalid_source" if isinstance(exc, IncompleteScan) else "remote"
            result["kinds"][kind] = {"error": error_code(exc), "stage": stage, "complete": False}
            continue
        try:
            mirror = await mirror_index(store, kind)
        except Exception as exc:
            result["kinds"][kind] = {"error": error_code(exc), "stage": "mirror", "complete": False}
            continue
        cursor = None
        if complete and kind in ("leads", "contacts"):
            checkpoint = await store.meta("cursor_" + kind)
            if type(checkpoint) is int and 0 < checkpoint <= result["checked_at"]:
                cursor = checkpoint
        row = compare(source, mirror, cursor=cursor)
        if kind == "contacts" and row["missing"] and cursor is not None:
            cutoff = cursor - CONTACT_OVERLAP_SECONDS
            stamps = [source[key][0] for key in source.keys() - mirror.keys()]
            row["outside_replay"] = sum(0 < stamp < cutoff for stamp in stamps)
            row["unknown_time"] = sum(stamp <= 0 for stamp in stamps)
        # amoCRM boʻsh javob berdi, lekin nusxada yozuv bor: bu "0 ta" emas,
        # oʻqib boʻlmagan holat.
        if not source and row["mirror"]:
            complete = False
            row["empty_source"] = True
        row["complete"] = complete
        result["kinds"][kind] = row
    result["ok"] = all(
        r.get("complete") and not (r.get("missing") or r.get("stale") or r.get("extra") or r.get("mirror_newer"))
        for r in result["kinds"].values()
    )
    sync = await store.meta("sync")
    result["last_sync"] = sync
    return result


def format_uz(report: dict[str, Any]) -> str:
    lines = ["amoCRM va Oisha nusxasi farqi"]
    if report.get("error") == "account_mismatch":
        lines.append("Nusxa boshqa amoCRM hisobidan olingan. Solishtirilmadi ❗")
        return "\n".join(lines)
    if report.get("error"):
        lines.append(f"Tekshirib boʻlmadi: {report['error']} ❗")
        return "\n".join(lines)
    for kind, row in report["kinds"].items():
        label = LABELS.get(kind, kind)
        if "error" in row:
            target = "Oisha nusxasini" if row.get("stage") == "mirror" else "amoCRM maʼlumotini"
            lines.append(f"• {label} boʻyicha {target} toʻliq oʻqib boʻlmadi ({row['error']})")
            continue
        if row.get("empty_source"):
            lines.append(f"• {label} boʻyicha amoCRMʼdan oʻqib boʻlmadi (boʻsh javob). Oisha nusxasida {row['mirror']} ta.")
            continue
        if not row["complete"]:
            lines.append(f"• {label} boʻyicha amoCRM toʻliq oʻqilmadi. Farqni aniqlab boʻlmadi.")
            continue
        older, same, untimed = stale_breakdown(row)
        text = (f"• {label}: amoCRM {row['source']}, Oisha {row['mirror']}, "
                f"yoʻq {row['missing']}, eski {older}, ortiqcha {row['extra']}")
        if same:
            text += f", vaqti teng, mazmuni farqli {same}"
        if untimed:
            text += f", vaqti tasdiqlanmagan, mazmuni farqli {untimed}"
        if row.get("mirror_newer"):
            text += f", Oishada yangiroq {row['mirror_newer']} (qayta tekshiring)"
        if "stale_after_cursor" in row:
            text += f", shundan sinxronlash boshlanganidan keyin yangilangan {row['stale_after_cursor']}"
        if row.get("outside_replay"):
            text += f", qayta tekshirish davridan oldin yangilangan {row['outside_replay']}"
        if row.get("unknown_time"):
            text += f", vaqti nomaʼlum {row['unknown_time']}"
        lines.append(text)
    sync = report.get("last_sync") or {}
    if sync.get("checked_at"):
        lines.append(f"Oxirgi sinxron: {time.strftime('%Y-%m-%d %H:%M', time.gmtime(sync['checked_at'] + 5 * 3600))} (Toshkent), holat: {sync.get('state')}")
    else:
        lines.append("Nusxa hali bir marta ham sinxron qilinmagan.")
    if any(not row.get("complete") for row in report["kinds"].values()):
        lines.append("Solishtirish qisman yakunlandi.")
        return "\n".join(lines)
    lines.append("Natija: farq yoʻq ✅" if report["ok"] else "Natija: farq bor ❗")
    return "\n".join(lines)
