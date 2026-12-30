"""Airtable Loyihalar jadvali uchun tizimli gigiyena va sogʻliq tekshiruvi.

Faol va tasniflanmagan loyihalardagi kritik buzilishlarni aniqlaydi:
mijozsiz karta, PM yoʻq, V1/V2 bosqich ziddiyati, boʻsh bosqich,
narxsiz toʻlov, muddatsiz yoki muddati oʻtgan faol kartalar.
"""
from __future__ import annotations

import html
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Iterable, Optional

from src.services.core.airtable.constants import is_inactive_stage

PROJECTS_TABLE_ID = "tblJbUobSlygSwYAI"
MAX_SECTION_ITEMS = 8

HYGIENE_FETCH_FIELDS: tuple[str, ...] = (
    "Loyiha ID",
    "Loyiha nomi",
    "Mijoz nomi",
    "PM",
    "Loyiha bosqichi",
    "Jarayon bosqichi (V2)",
    "END sana",
    "Jami loyiha narxi (UZS)",
    "Sof to\u0027langan (UZS)",
    "Keyingi qadam",
)


@dataclass(frozen=True)
class HygieneIssue:
    record_id: str
    name: str
    pm_name: str
    problems: tuple[str, ...]
    overdue_days: int = 0


@dataclass
class HygieneReport:
    critical: list[HygieneIssue] = field(default_factory=list)
    overdue: list[HygieneIssue] = field(default_factory=list)
    missing_deadline: list[HygieneIssue] = field(default_factory=list)
    active_total: int = 0
    missing_next_step_count: int = 0

    @property
    def has_issues(self) -> bool:
        return bool(self.critical or self.overdue or self.missing_deadline)


def _to_float(value) -> float:
    try:
        return float(value) if value not in (None, "") else 0.0
    except (TypeError, ValueError):
        return 0.0


def _parse_date(value) -> Optional[date]:
    if not value or not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value[:10]).date()
    except ValueError:
        return None


def _card_label(fields: dict, record_id: str) -> str:
    pid = str(fields.get("Loyiha ID") or "").strip()
    name = str(fields.get("Loyiha nomi") or "").strip() or str(fields.get("Loyihani nomi?") or "").strip()
    if pid and name:
        return f"{pid} {name}"
    return name or pid or record_id


def _is_cancelled(v1: str, v2: str) -> bool:
    for val in (v1, v2):
        low = val.strip().lower()
        if "bekor" in low or "cancel" in low:
            return True
    return False


def _check_active_dates(
    rid: str,
    label: str,
    pm_name: str,
    end: Optional[date],
    today: date,
    critical_probs: list[str],
    report: HygieneReport,
) -> None:
    if end is None:
        report.missing_deadline.append(
            HygieneIssue(record_id=rid, name=label, pm_name=pm_name, problems=("Muddat yoʻq",))
        )
    elif end < today:
        days = (today - end).days
        report.overdue.append(
            HygieneIssue(
                record_id=rid,
                name=label,
                pm_name=pm_name,
                problems=(f"{days} kun oʻtgan",),
                overdue_days=days,
            )
        )
    elif end == today:
        critical_probs.append("Bugun muddat")
    elif end == today + timedelta(days=1):
        critical_probs.append("Ertaga muddat")


def _inspect_record(
    rec: dict,
    team_names: dict[str, str],
    today: date,
    report: HygieneReport,
) -> None:
    fields = rec.get("fields") or {}
    rid = str(rec.get("id") or "")
    v1 = str(fields.get("Loyiha bosqichi") or "").strip()
    v2 = str(fields.get("Jarayon bosqichi (V2)") or "").strip()
    v1_done = is_inactive_stage(v1)
    v2_done = is_inactive_stage(v2)
    is_active = (bool(v2) and not v2_done) or (not v2 and not v1_done)

    pm_ids = fields.get("PM") or []
    pm_name = team_names.get(pm_ids[0], "") if isinstance(pm_ids, list) and pm_ids else ""
    label = _card_label(fields, rid)

    critical_probs: list[str] = []
    if not v2:
        critical_probs.append("Bosqich (V2) boʻsh")
    elif v1 and v1_done != v2_done:
        critical_probs.append("Bosqich ziddiyati (V1/V2)")
    if not fields.get("Mijoz nomi") and not _is_cancelled(v1, v2):
        critical_probs.append("Mijoz yoʻq")
    if _to_float(fields.get("Sof to\u0027langan (UZS)")) > 0 and _to_float(fields.get("Jami loyiha narxi (UZS)")) <= 0:
        critical_probs.append("Narx boʻsh, toʻlov bor")

    if is_active:
        report.active_total += 1
        if not str(fields.get("Keyingi qadam") or "").strip():
            report.missing_next_step_count += 1
        if not pm_ids:
            critical_probs.append("PM yoʻq")
        _check_active_dates(rid, label, pm_name, _parse_date(fields.get("END sana")), today, critical_probs, report)

    if critical_probs:
        report.critical.append(
            HygieneIssue(record_id=rid, name=label, pm_name=pm_name, problems=tuple(critical_probs))
        )


def collect_hygiene_issues(
    projects: Iterable[dict],
    team_names: dict[str, str],
    today: date,
) -> HygieneReport:
    """Loyihalar jadvalidagi barcha tizimli gigiyena muammolarini yigʻadi."""
    report = HygieneReport()
    for rec in projects:
        _inspect_record(rec, team_names, today, report)
    report.overdue.sort(key=lambda item: item.overdue_days)
    return report


def _link(base_id: str, issue: HygieneIssue) -> str:
    url = f"https://airtable.com/{base_id}/{PROJECTS_TABLE_ID}/{issue.record_id}"
    return f"<a href=\"{url}\">{html.escape(issue.name)}</a>"


def _render_list(title: str, items: list[HygieneIssue], base_id: str) -> list[str]:
    if not items:
        return []
    lines = [f"<b>{title} ({len(items)} ta):</b>"]
    for item in items[:MAX_SECTION_ITEMS]:
        pm_tag = f" ({html.escape(item.pm_name)})" if item.pm_name else ""
        lines.append(f"• {_link(base_id, item)}{pm_tag} — {html.escape(', '.join(item.problems))}")
    if len(items) > MAX_SECTION_ITEMS:
        lines.append(f"… yana {len(items) - MAX_SECTION_ITEMS} ta loyiha")
    return lines


def format_hygiene_section(report: HygieneReport, base_id: str) -> Optional[str]:
    """Gigiyena muammolarini Telegram HTML boʻlimi sifatida qaytaradi."""
    if not report.has_issues:
        return None
    blocks: list[str] = ["<b>🛡 Airtable: loyihalar gigiyenasi</b>"]
    for title, items in (
        ("🔴 Kritik / ziddiyatli kartalar", report.critical),
        ("⏰ Muddati oʻtgan faol loyihalar", report.overdue),
        ("📅 Muddatsiz faol loyihalar", report.missing_deadline),
    ):
        rendered = _render_list(title, items, base_id)
        if rendered:
            blocks.append("")
            blocks.extend(rendered)
    if report.active_total and report.missing_next_step_count:
        blocks.append("")
        blocks.append(
            f"📌 Keyingi qadam boʻsh: <b>{report.missing_next_step_count}/{report.active_total}</b> faol loyiha"
        )
    return "\n".join(blocks).strip()
