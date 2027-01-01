"""Telegram tarixidan javob kutayotgan nom tekshiruvlarini yigʻadi (faqat oʻqish).

Manbalar:
- Sotuv guruhidagi "TOʻLOV TASDIQLASH" kartalari, toʻlov turi ekspert tekshiruvi.
- Sotuv guruhidagi `#tekshiruv Nom` xabarlari (umumiy tekshiruv soʻrovi).
- `config/name_checks_seed.json` (avval qoʻlda topilgan ochiq soʻrovlar).

Javob berilgan deb hisoblanadi, agar Kappanboy:
- ekspert uchun: nomga mos mijoz guruhida soʻrovdan keyin jamoa aʼzosi xulosa faylini
  yuborgan yoki ekspert natijani yozma tasdiqlagan boʻlsa;
- `#tekshiruv` uchun: oʻsha xabarga reply qilgan boʻlsa;
- har qanday turda: ertalabki roʻyxatga raqamini yozib "bajarildi" deb belgilagan boʻlsa.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set

from src.services.core.name_checks.models import (
    EXPERT,
    GENERAL,
    NameCheck,
    expert_card,
    fold,
    request_name,
    sales_link,
)

logger = logging.getLogger("NameCheckCollector")

LOOKBACK_DAYS = 30
# Band kunda (bayram tabriklari) jim mijoz guruhi oxirgi 500 chatdan chiqib ketadi (2027-01-01)
DIALOG_LIMIT = 1500
SEED_PATH = Path(__file__).resolve().parents[4] / "config" / "name_checks_seed.json"


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _sender_label(sender_id: Optional[int], fallback: str) -> str:
    try:
        from src.services.core.crm.team_roster import find_staff

        member = find_staff(sender_id) if sender_id else None
        if member:
            return member.name.split()[0]
    except Exception:
        logger.debug("[NAME_CHECK] roster lookup failed", exc_info=True)
    return fallback or "nomaʼlum"


async def _iter_since(client: Any, chat: Any, since: datetime, **kwargs: Any):
    async for msg in client.iter_messages(chat, **kwargs):
        if _aware(msg.date) < since:
            break
        yield msg


async def collect_requests(client: Any, group_id: int, now: datetime) -> List[NameCheck]:
    """Sotuv guruhidan ekspert toʻlovlari va #tekshiruv soʻrovlarini oladi."""
    since = _aware(now) - timedelta(days=LOOKBACK_DAYS)
    items: List[NameCheck] = []
    async for msg in _iter_since(client, group_id, since, search="TASDIQLASH", limit=300):
        card = expert_card(getattr(msg, "message", "") or "")
        if card:
            seller = card["seller"] or _sender_label(getattr(msg, "sender_id", None), "")
            items.append(NameCheck(f"exp:{msg.id}", EXPERT, card["name"], seller, _aware(msg.date), sales_link(msg.id)))
    staff = _staff_ids(0)
    async for msg in _iter_since(client, group_id, since, search="#tekshiruv", limit=200):
        # Faqat jamoa aʼzolarining soʻrovi: Oisha botining yoʻriqnoma va eslatmalaridagi
        # "#tekshiruv Nom" namunalari soʻrov hisoblanmaydi.
        if getattr(msg, "sender_id", None) not in staff:
            continue
        name = request_name(getattr(msg, "message", "") or "")
        if name and name.casefold() != "nom":
            seller = _sender_label(getattr(msg, "sender_id", None), "")
            items.append(NameCheck(f"req:{msg.id}", GENERAL, name, seller, _aware(msg.date), sales_link(msg.id)))
    return items


def load_seed(path: Path = SEED_PATH) -> List[NameCheck]:
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except Exception:
        logger.warning("[NAME_CHECK] seed file unreadable", exc_info=True)
        return []
    items = []
    for row in rows:
        since = datetime.fromisoformat(row["since"]).replace(tzinfo=timezone.utc)
        items.append(NameCheck(f"seed:{row['key']}", row.get("kind", GENERAL), row["name"],
                               row.get("seller") or "nomaʼlum", since, row.get("link")))
    return items


async def kappan_replied_ids(client: Any, group_id: int, kappan_id: int, now: datetime) -> Set[int]:
    """Kappanboy sotuv guruhida qaysi xabarlarga reply qilganini qaytaradi."""
    since = _aware(now) - timedelta(days=LOOKBACK_DAYS)
    ids: Set[int] = set()
    async for msg in _iter_since(client, group_id, since, from_user=kappan_id, limit=500):
        reply = getattr(msg, "reply_to", None)
        rid = getattr(reply, "reply_to_msg_id", None) if reply else None
        if rid:
            ids.add(int(rid))
    return ids


_RESULT_FILE_RE = re.compile(r"\b(?:xulosa(?:si)?|ekspert|ekpsert|expert|teksh?iruv(?:i)?)\b")
_RESULT_TEXT_RE = re.compile(
    r"\bxulosa(?:si|ngiz)?(?:ni)? (?:natijasi )?"
    r"(?:chiqdi|yuborildi|yubordim|yubordik|yetkazildi|taqdim etildi|ijobiy|salbiy)\b"
    r"(?! (?:emas|deb|degan|boʻlsa|bolsa|mi)\b)"
)


def _words(text: str) -> str:
    normalized = re.sub(r"(?<=[og])['ʻʼ’‘`]", "", fold(text))
    return " ".join(re.findall(r"[^\W_]+", normalized))


def _project_names(text: str) -> set[str]:
    """Compare whole project labels. A similar name in a different group is not evidence."""
    names = set()
    for part in text.split("|"):
        label = _words(part)
        # Only strip a service suffix, never shorten a longer brand to a shared prefix.
        suffix = _RESULT_FILE_RE.search(label)
        if suffix and not _RESULT_FILE_RE.sub("", label[suffix.start():]).strip():
            label = label[:suffix.start()].strip()
        if len(label) >= 4 and not label.isdigit() and label != "jon branding":
            names.add(label)
    return names


def _staff_ids(kappan_id: int) -> Set[int]:
    ids = {int(kappan_id)} if kappan_id else set()
    try:
        from src.services.core.crm.team_roster import get_active_staff

        ids |= {int(m.tg_user_id) for m in get_active_staff() if getattr(m, "tg_user_id", None)}
    except Exception:
        logger.debug("[NAME_CHECK] staff list unavailable", exc_info=True)
    return ids


def is_result_message(msg: Any, text_ok: bool = True, project: str | None = None) -> bool:
    """A signed-off text or a named review document. Other PDFs can be invoices or applications."""
    if getattr(msg, "voice", False):
        return False
    file = getattr(msg, "file", None)
    if getattr(msg, "document", None) is None:
        text = getattr(msg, "message", "") or ""
        return text_ok and "?" not in text and bool(_RESULT_TEXT_RE.search(_words(text)))
    name = getattr(file, "name", None) or ""
    label = _words(Path(name).stem)
    if not _RESULT_FILE_RE.search(label):
        return False
    if project is None:
        return True
    # Accept a matching project or a generic review filename in the verified project group.
    identity = " ".join(_RESULT_FILE_RE.sub("", label).split())
    return identity == project or (not identity and text_ok)


async def _answered_in_group(
    client: Any, entity: Any, staff_ids: set[int], since: datetime, project: str, kappan_id: int | None,
) -> bool:
    async for msg in _iter_since(client, entity, since, limit=80):
        sender = getattr(msg, "sender_id", None)
        if sender in staff_ids and is_result_message(msg, text_ok=sender == kappan_id, project=project):
            return True
    return False


async def expert_answered(
    client: Any, item: NameCheck, staff_ids: Set[int], dialogs: Iterable[Any], skip_ids: Set[int],
    kappan_id: Optional[int] = None,
) -> bool | None:
    """Return None if matching history was inaccessible and no other group proved delivery."""
    names = _project_names(item.name)
    if not names:
        return False
    unread = False
    for dialog in dialogs:
        if dialog.id in skip_ids or dialog.id >= 0 or getattr(dialog, "is_user", False):
            continue
        title = _words((getattr(dialog, "name", "") or "").split("|")[0])
        if title not in names:
            continue
        try:
            if await _answered_in_group(client, dialog.entity, staff_ids, item.since, title, kappan_id):
                return True
        except Exception:
            unread = True
            logger.warning("[NAME_CHECK] client group %s not read", getattr(dialog, "id", None), exc_info=True)
    return None if unread else False


async def pending_checks(
    client: Any, group_id: int, kappan_id: int, now: datetime, done: Dict[str, Any],
    answered: Optional[Set[str]] = None,
) -> List[NameCheck]:
    """Javob kutayotgan soʻrovlar: ekspert avval, har turda eng eskisi birinchi.

    `answered` berilsa, javobi topilgan soʻrovlar kaliti unga qoʻshiladi.
    """
    items = await collect_requests(client, group_id, now) + load_seed()
    items = [i for i in items if i.key not in done]
    replied = await kappan_replied_ids(client, group_id, kappan_id, now)
    dialogs = [d async for d in client.iter_dialogs(limit=DIALOG_LIMIT)] if any(i.kind == EXPERT for i in items) else []
    staff = _staff_ids(kappan_id)
    pending: List[NameCheck] = []
    for item in items:
        found = item.key.startswith("req:") and int(item.key[4:]) in replied
        if not found and item.kind == EXPERT:
            found = await expert_answered(client, item, staff, dialogs, {group_id}, kappan_id)
            if found is None:
                continue  # Defer this request only, without recording it as done.
        if not found:
            pending.append(item)
        elif answered is not None:
            answered.add(item.key)
    pending.sort(key=lambda i: (i.kind != EXPERT, i.since))
    return pending
