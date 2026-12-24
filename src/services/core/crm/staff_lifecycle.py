"""Xodimni ishga olish va ishdan boʻshatish: bitta buyruq bilan hamma roʻyxatlar.

Egasi Oishaga yozadi (faqat egasi, shaxsiy chatda):
- "Aziza Karimova ishga kirdi, lavozimi sotuv menejeri, @aziza_jb"
- "Aziza ishdan ketdi"  (yoki ``/ishga_ol``, ``/boshat`` buyruqlari)

Oʻzgarish ``staff_changes`` jadvaliga yoziladi; ``team_roster.get_active_staff``
uni oʻqiydi, shu sabab jamoa chatlari (tasdiqsiz yozish), CRM sotuvchilar
roʻyxati, teg va ism xaritalari, kunlik ustuvorlik roʻyxati bir yoʻla yangilanadi.
Qoʻshimcha joylar: davomat (``employees.is_active``), web-CRM sotuvchi kirishi,
Hermes kechki sarhisob roʻyxati. Har biri alohida hisobot qatori beradi.
"""
from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import unicodedata
from dataclasses import dataclass, field
from typing import Any, List, Optional

from src.services.core.crm import staff_changes
from src.services.core.crm.team_roster import (
    DEFAULT_DB_PATH, StaffMember, find_staff, get_active_staff,
)

logger = logging.getLogger(__name__)

STANDUP_JOB_NAME = "kechki-sarhisob-18-00"
# ai_agent_orchestrator.DEFAULT_HERMES_JOBS_PATH bilan bir xil (u modul settings ni yuklaydi).
HERMES_JOBS_PATH = os.getenv("HERMES_JOBS_PATH", "/home/hermes/.hermes/cron/jobs.json")
_APOS = "'ʻʼ’`"
HIRE_RE = re.compile(
    rf"(?i)^\s*(?:/ishga_ol(?:@\w+)?\s+(?P<cmd>.+)|(?P<name>[^,\n]+?)\s+ishga\s+"
    rf"(?:kirdi|olindi|qabul\s+qilindi)\b(?P<rest>.*))$",
    re.S,
)
FIRE_RE = re.compile(
    rf"(?i)^\s*(?:/bo[{_APOS}]?shat(?:@\w+)?\s+(?P<cmd>.+)|(?P<name>[^,\n]+?)\s+ishdan\s+"
    rf"(?:ketdi|chiqdi|bo[{_APOS}]?shatildi|bo[{_APOS}]?shadi|haydaldi)\b.*)$",
    re.S,
)
_HANDLE_RE = re.compile(r"(?<![\w.])@([A-Za-z][A-Za-z0-9_]{3,31})\b")
_PHONE_RE = re.compile(r"\+?998[\s-]?\d{2}[\s-]?\d{3}[\s-]?\d{2}[\s-]?\d{2}")
_TG_ID_RE = re.compile(r"\b(?:id\s*[:=]?\s*)?(\d{6,12})\b", re.I)
_TITLE_RE = re.compile(r"(?i)lavozim(?:i)?\s*[:\-–]?\s*([^,@\n]+)")

# Tartib muhim: aniq boʻlim soʻzlari "menejer" dan oldin tekshiriladi
# ("Loyiha menejeri", "SMM menejer", "Moliya menejeri" sotuvchi emas).
_ROLE_WORDS = (
    ("specialist", ("loyiha", "project", "pm", "patent", "huquq", "yurist")),
    ("designer", ("dizayn", "design")),
    ("marketing", ("target", "marketing", "smm", "kontent", "content", "mobilograf")),
    ("finance", ("hisobchi", "moliya", "buxgalter", "finans")),
    ("seller", ("sotuv", "sales", "closer", "setter", "operator", "menejer", "manager")),
)


@dataclass
class StaffCommand:
    kind: str  # "hire" | "fire"
    name: str
    title: str = ""
    tg_username: str = ""
    tg_user_id: Optional[int] = None
    phone: str = ""


@dataclass
class StaffResult:
    ok: bool
    lines: List[str] = field(default_factory=list)
    member: Optional[StaffMember] = None


def _clean_name(raw: str) -> str:
    name = _HANDLE_RE.sub("", raw or "")
    name = re.sub(r"[\"«»“”]", "", name)
    return " ".join(name.replace(",", " ").split()).strip(" .:-")


def parse_staff_command(text: str) -> Optional[StaffCommand]:
    text = (text or "").strip()
    m = FIRE_RE.match(text)
    if m:
        name = _clean_name(m.group("cmd") or m.group("name") or "")
        return StaffCommand("fire", name) if name else None
    m = HIRE_RE.match(text)
    if not m:
        return None
    if m.group("cmd"):
        parts = [p.strip() for p in m.group("cmd").split("|")]
        name, rest = parts[0], " ".join(f"lavozimi {parts[1]}," if i == 1 else p for i, p in enumerate(parts[1:], 1))
    else:
        name, rest = m.group("name"), m.group("rest") or ""
    name = _clean_name(name)
    if not name:
        return None
    title_m = _TITLE_RE.search(rest)
    handle_m = _HANDLE_RE.search(rest) or _HANDLE_RE.search(m.group("name") or "")
    phone_m = _PHONE_RE.search(rest)
    rest_wo_phone = _PHONE_RE.sub(" ", rest)
    id_m = _TG_ID_RE.search(rest_wo_phone)
    return StaffCommand(
        "hire", name,
        title=title_m.group(1).strip(" .") if title_m else "",
        tg_username=f"@{handle_m.group(1)}" if handle_m else "",
        tg_user_id=int(id_m.group(1)) if id_m else None,
        phone=re.sub(r"[\s-]", "", phone_m.group(0)) if phone_m else "",
    )


def role_from_title(title: str) -> str:
    tokens = re.findall(r"[a-z]+", (title or "").lower())
    for role, words in _ROLE_WORDS:
        if any(tok.startswith(w) for tok in tokens for w in words):
            return role
    return "specialist"


def make_slug(name: str, taken: set[str]) -> str:
    first = (name.split() or ["xodim"])[0]
    ascii_name = unicodedata.normalize("NFKD", first).encode("ascii", "ignore").decode()
    base = re.sub(r"[^a-z0-9]", "", ascii_name.lower()) or "xodim"
    slug, n = base, 2
    while slug in taken:
        slug, n = f"{base}{n}", n + 1
    return slug


def _taken_slugs(db_path: str) -> set[str]:
    from src.services.core.crm.team_roster import EXCLUDED_NON_STAFF_SLUGS, all_known_staff

    return {m.slug for m in all_known_staff(db_path)} | set(staff_changes.read_changes(db_path)) | EXCLUDED_NON_STAFF_SLUGS


def _name_matches(name: str, db_path: str) -> List[StaffMember]:
    words = [w.lower() for w in name.split()]
    first = words[0] if words else ""
    hits = []
    for m in get_active_staff(include_owner=True, db_path=db_path):
        keys = {m.slug, m.name.lower(), m.name.split()[0].lower(), *(a.lower() for a in m.aliases)}
        if name.lower() in keys or (len(words) == 1 and first in keys):
            hits.append(m)
    return hits


def _exact_identity(name: str, db_path: str) -> Optional[StaffMember]:
    """Faqat aniq slug, Telegram ID yoki @username boʻyicha (ism boʻlagi emas)."""
    raw = name.strip()
    if not (raw.startswith("@") or raw.isdigit() or " " not in raw):
        return None
    member = find_staff(raw, db_path=db_path)
    if member is None:
        return None
    clean = raw.lstrip("@").lower()
    exact = {member.slug, str(member.tg_user_id or ""), member.tg_username.lstrip("@").lower()}
    return member if clean in exact else None


def resolve_for_fire(name: str, db_path: str = DEFAULT_DB_PATH) -> StaffResult:
    hits = _name_matches(name, db_path)
    if len(hits) > 1:
        names = ", ".join(h.name for h in hits)
        return StaffResult(False, [f"«{name}» bir nechta xodimga mos: {names}. Toʻliq ismini yozing."])
    member = hits[0] if hits else _exact_identity(name, db_path)
    if member is None:
        return StaffResult(False, [f"«{name}» ismli faol xodim topilmadi. Roʻyxatda bormi, tekshiring."])
    if member.role == "admin":
        return StaffResult(False, ["Rahbarni roʻyxatdan chiqarib boʻlmaydi."])
    return StaffResult(True, member=member)


def fire_preview(member: StaffMember) -> List[str]:
    """Boʻshatishdan oldin egasiga koʻrsatiladigan oʻzgarishlar."""
    who = member.name + (f" ({member.tg_username})" if member.tg_username else "")
    lines = [
        f"{who}, {member.title or member.role}. Ishdan ketgan deb belgilanadi:",
        "• jamoa roʻyxatidan chiqadi: Oisha unga tasdiqsiz yozmaydi, teg va CRM roʻyxatlarida koʻrinmaydi",
        "• kunlik ustuvorlik roʻyxatidan chiqadi",
        "• davomatda nofaol boʻladi (tarixi saqlanadi)",
        "• kechki sarhisob roʻyxatidan olib tashlanadi",
    ]
    if member.role == "seller":
        lines.append("• web-CRM ga kirishi yopiladi")
    lines.append("Hech qanday yozuv oʻchirilmaydi, keyin qayta ishga olsa boʻladi.")
    return lines


def _close_seller_login(slug: str, db_path: str) -> Optional[bool]:
    """Web-CRM sotuvchi akkaunti va sessiyalarini oʻchiradi. None: jadval yoʻq."""
    if not os.path.exists(db_path):
        return None
    conn = sqlite3.connect(db_path, timeout=5.0)
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "crm_seller_accounts" not in tables:
            return None
        if "crm_seller_sessions" in tables:
            conn.execute("DELETE FROM crm_seller_sessions WHERE seller_slug = ?", (slug,))
        cur = conn.execute("DELETE FROM crm_seller_accounts WHERE slug = ?", (slug,))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


async def _find_attendance_employees(db: Any, member: StaffMember, active: bool) -> list:
    """Telegram ID boʻyicha; ID yoʻq boʻlsa faqat aniq ism boʻyicha va faqat bitta mos kelsa."""
    want = 0 if active else 1
    if member.tg_user_id:
        return list(await db.execute("SELECT id, telegram_id FROM employees WHERE telegram_id = ? AND is_active = ?",
                                     [member.tg_user_id, want]) or [])
    rows = list(await db.execute("SELECT id, telegram_id FROM employees WHERE lower(name) = lower(?) AND is_active = ?",
                                 [member.name, want]) or [])
    return rows if len(rows) == 1 else []


async def _attendance_set_active(member: StaffMember, *, active: bool, actor: str,
                                 db: Any = None) -> tuple[str, Optional[int]]:
    """Natija va davomatdagi Telegram ID (roʻyxatda ID boʻlmasa, shu yerdan olinadi)."""
    if db is None:
        from src.database_pool import db_pool as db
    from src.services.core.attendance import audit

    rows = await _find_attendance_employees(db, member, active)
    found_tg: Optional[int] = None
    for row in rows:
        emp_id = int(row[0])
        found_tg = int(row[1]) if row[1] else found_tg
        await db.execute("UPDATE employees SET is_active = ? WHERE id = ?", [1 if active else 0, emp_id])
        await audit.log(db, actor=actor, action="employee_rehired" if active else "employee_left",
                        entity="employee", entity_id=emp_id, details={"telegram_id": found_tg})
    if rows:
        await db.commit()
        return "done", found_tg
    return ("none" if member.tg_user_id else "skip"), None


def edit_standup_prompt(prompt: str, *, add: Optional[StaffMember] = None, remove: Optional[StaffMember] = None) -> str:
    """Kechki sarhisob matnidagi raqamli roʻyxatni tahrirlaydi, qolgan matnga tegmaydi."""
    lines = prompt.split("\n")
    idx = [i for i, ln in enumerate(lines) if re.match(r"^\d+\.\s", ln)]
    if not idx:
        return prompt
    items = [re.sub(r"^\d+\.\s*", "", lines[i]) for i in idx]
    if remove is not None:
        keys = {remove.name.lower(), *(f"@{remove.tg_username.lstrip('@').lower()}" for _ in [0] if remove.tg_username)}
        items = [it for it in items if not ({it.lower(), *it.lower().split()} & keys
                                            or it.lower().startswith(remove.name.lower()))]
    if add is not None and not any(it.lower().startswith(add.name.lower()) for it in items):
        entry = f"{add.name} {add.tg_username}".strip()
        owner_pos = next((k for k, it in enumerate(items) if "baxtiyorjon" in it.lower()), len(items))
        items.insert(owner_pos, entry)
    numbered = [f"{n}. {it}" for n, it in enumerate(items, 1)]
    return "\n".join(lines[: idx[0]] + numbered + lines[idx[-1] + 1:])


def _update_standup(jobs_path: Optional[str], **change: Any) -> str:
    path = jobs_path or HERMES_JOBS_PATH
    if not os.path.exists(path):
        return "missing"
    try:
        with open(path, "r", encoding="utf-8") as fh:
            payload = json.load(fh)
    except (OSError, ValueError):
        return "failed"
    jobs = payload.get("jobs") or [] if isinstance(payload, dict) else []
    job = next((j for j in jobs if str(j.get("name") or "").lower() == STANDUP_JOB_NAME), None)
    if job is None:
        return "missing"
    new_prompt = edit_standup_prompt(str(job.get("prompt") or ""), **change)
    if new_prompt == job.get("prompt"):
        return "same"
    job["prompt"] = new_prompt
    tmp = f"{path}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except OSError:
        logger.warning("[STAFF] Hermes jobs.json yozilmadi: %s", path, exc_info=True)
        return "failed"
    return "done"


_STANDUP_TEXT = {
    "done": "✅ Kechki sarhisob (18:00) roʻyxati yangilandi",
    "same": "✅ Kechki sarhisob roʻyxatida oʻzgarish kerak emas edi",
    "missing": "⚠️ Kechki sarhisob vazifasi serverda topilmadi, roʻyxat yangilanmadi",
    "failed": "⚠️ Kechki sarhisob roʻyxatini yozib boʻlmadi (ruxsat yoʻq)",
}


async def apply_fire(member: StaffMember, *, actor: str, db_path: str = DEFAULT_DB_PATH,
                     jobs_path: Optional[str] = None, attendance_db: Any = None) -> StaffResult:
    lines = [f"🚪 {member.name} ishdan ketgan deb belgilandi.",
             "✅ Jamoa roʻyxati, jamoa chatlari, CRM va teg roʻyxatlari, kunlik ustuvorlik"]
    tg_user_id = member.tg_user_id
    try:
        att, linked_tg = await _attendance_set_active(member, active=False, actor=actor, db=attendance_db)
        tg_user_id = tg_user_id or linked_tg
        lines.append({"done": "✅ Davomatda nofaol qilindi", "none": "ℹ️ Davomatda faol yozuvi yoʻq edi",
                      "skip": "⚠️ Davomatda topilmadi: HR panelda tekshiring"}[att])
    except Exception:
        logger.warning("[STAFF] davomat yangilanmadi", exc_info=True)
        lines.append("⚠️ Davomat yangilanmadi (xato, jurnalda bor)")
    staff_changes.record_leave(
        db_path, slug=member.slug, name=member.name, role=member.role, title=member.title,
        tg_user_id=tg_user_id, tg_username=member.tg_username, changed_by=actor,
    )
    try:
        closed = _close_seller_login(member.slug, db_path)
        if closed:
            lines.append("✅ Web-CRM kirishi yopildi")
    except sqlite3.Error:
        logger.warning("[STAFF] web-CRM akkaunti yopilmadi", exc_info=True)
        lines.append("⚠️ Web-CRM kirishi yopilmadi (xato)")
    lines.append(_STANDUP_TEXT[_update_standup(jobs_path, remove=member)])
    return StaffResult(True, lines, member)


def _already_active(cmd: StaffCommand, db_path: str) -> Optional[StaffMember]:
    """Toʻliq ismi, Telegram ID yoki @username bir xil faol xodim."""
    handle = cmd.tg_username.lstrip("@").lower()
    for m in get_active_staff(include_owner=True, db_path=db_path):
        if m.name.lower() == cmd.name.lower():
            return m
        if cmd.tg_user_id and m.tg_user_id == cmd.tg_user_id:
            return m
        if handle and m.tg_username.lstrip("@").lower() == handle:
            return m
    return None


async def apply_hire(cmd: StaffCommand, *, actor: str, db_path: str = DEFAULT_DB_PATH,
                     jobs_path: Optional[str] = None, attendance_db: Any = None) -> StaffResult:
    same = _already_active(cmd, db_path)
    if same is not None:
        return StaffResult(False, [f"{same.name} allaqachon jamoada."])
    changes = staff_changes.read_changes(db_path)
    rehire = next((slug for slug, row in changes.items() if row.get("action") == "left"
                   and str(row.get("name") or "").lower() == cmd.name.lower()), None)
    old = changes.get(rehire, {}) if rehire else {}
    slug = rehire or make_slug(cmd.name, _taken_slugs(db_path))
    title = cmd.title or str(old.get("title") or "")
    member = StaffMember(
        slug=slug, name=cmd.name, role=role_from_title(title) if title else str(old.get("role") or "specialist"),
        title=title, tg_user_id=cmd.tg_user_id or old.get("tg_user_id"),
        tg_username=cmd.tg_username or str(old.get("tg_username") or ""), phone=cmd.phone,
        aliases=(slug, cmd.name.split()[0].lower(), cmd.name.lower()),
    )
    staff_changes.record_hire(
        db_path, slug=member.slug, name=member.name, role=member.role, title=member.title,
        tg_user_id=member.tg_user_id, tg_username=member.tg_username, phone=member.phone,
        aliases=member.aliases, changed_by=actor,
    )
    lines = [f"🎉 {member.name} jamoaga qoʻshildi: {member.title or 'lavozim yozilmagan'} (rol: {member.role}).",
             "✅ Jamoa roʻyxati, CRM va teg roʻyxatlari"]
    if member.tg_user_id or member.tg_username:
        lines.append("✅ Jamoa chati: Oisha unga tasdiqsiz yoza oladi")
    else:
        lines.append("⚠️ Telegram @username yoki ID berilmagan: jamoa chati va teg ishlamaydi")
    if member.role in ("seller", "finance") and not member.tg_user_id:
        lines.append("⚠️ Telegram ID boʻlmagani uchun kunlik ustuvorlik roʻyxatiga qoʻshilmadi")
    if rehire:
        try:
            await _attendance_set_active(member, active=True, actor=actor, db=attendance_db)
        except Exception:
            logger.warning("[STAFF] davomat qayta faollashmadi", exc_info=True)
    lines.append("ℹ️ Davomat: xodim @jonairobot ga /ulanish yuboradi, siz HR panelda tasdiqlaysiz")
    if member.role == "seller":
        lines.append("ℹ️ Web-CRM kirishi (PIN) alohida ochiladi")
    lines.append(_STANDUP_TEXT[_update_standup(jobs_path, add=member)])
    return StaffResult(True, lines, member)
