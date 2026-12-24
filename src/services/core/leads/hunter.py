"""Hunter: amoCRM "Sotuv" → "Yangi LEads" ga lid yozadigan yagona yo'l.

Har nomzod `hunter_candidates` jurnaliga yoziladi (jarayon qayta ishga tushsa
ham yo'qolmaydi). Shaxs `hunter_keys` orqali aniqlanadi: telefon va manba ID
(`tg:<user_id>`) — ikkalasi ham bir xil lidga bog'lanadi.

- Kalitlar tekshiruvdan oldin birgalikda band qilinadi va jurnalga yozilguncha saqlanadi:
  bir vaqtda kelgan ikki nomzoddan faqat bittasi amoCRM'ga yozadi.
- Mavjud lid bo'lsa, u amoCRM'da qayta tekshiriladi: aktiv bo'lsa — izoh,
  yopilgan (142/143) bo'lsa — yangi bitim ochiladi.
- Kunlik limit (`HUNTER_DAILY_LIMIT`, default 20) faqat `kind != "inbound"`
  nomzodlarga. Mijozning o'zi yozgan (inbound) lidi hech qachon tashlanmaydi.

- `telegram_dm` hech qachon yangi bitim ochmaydi: amoCRMʼning Telegram integratsiyasi
  har yozgan mijozni oʻzi "Неразобранное"/yangi bitimga tushiradi. Hunter faqat
  mavjud aktiv bitimga izoh qoʻshadi, topilmasa `skipped`.

Rejani ko'ring: `docs/agents/hunter-flow-plan.md`.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from src.services.core.crm.amocrm_pipeline_config import (
    SALES_NEW_STATUS_ID,
    SALES_PIPELINE_ID,
    STATUS_WON,
)
from src.time_utils import get_local_now, is_quiet_hours

from . import hunter_claims as claims

logger = logging.getLogger(__name__)

INBOUND = "inbound"
SIGNAL = "signal"
TELEGRAM_DM = "telegram_dm"
INSTAGRAM = "instagram"
# Instagram lidi faqat Sotuv voronkasidagi bitimga qoʻshiladi (loyiha bitimiga emas)
# va avtomatik biriktirilmaydi: uni sotuvchi «Kim oladi?» tugmasi bilan oʻzi oladi.
# Manba boʻyicha aniqlanadi, shuning uchun retry_pending ham shu qoidaga amal qiladi.
_SALES_ONLY_SOURCES = {INSTAGRAM}
_NO_AUTO_ASSIGN_SOURCES = {INSTAGRAM}
DEFAULT_DAILY_LIMIT = 20
STATUS_LOST = 143
_CLOSED_STATUSES = {STATUS_WON, STATUS_LOST}
# Faqat tashqi yozuv hali boshlanmagan kalitni qayta olish mumkin.
_RESERVATION_TTL_SECONDS = 300
MAX_ATTEMPTS = 5
_RETRY_AFTER_SECONDS = 600

_SCHEMA = [
    """CREATE TABLE IF NOT EXISTS hunter_candidates (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        dedup_key TEXT NOT NULL,
        source TEXT NOT NULL,
        kind TEXT NOT NULL,
        name TEXT NOT NULL,
        phone TEXT,
        external_id TEXT,
        custom_fields TEXT,
        note TEXT,
        state TEXT NOT NULL,
        lead_id INTEGER,
        attempts INTEGER NOT NULL DEFAULT 0,
        error TEXT,
        notified INTEGER NOT NULL DEFAULT 0,
        day TEXT NOT NULL,
        created_at INTEGER NOT NULL,
        changed_at INTEGER NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS hunter_event ON hunter_candidates(source, external_id, id)",
    "CREATE INDEX IF NOT EXISTS hunter_candidates_day ON hunter_candidates(day, kind, state)",
    claims.KEY_SCHEMA,
]

# pending: yozilmadi, qayta urinish kerak; sent: yangi bitim; duplicate: aktiv
# bitimga izoh qoʻshildi; limited: kunlik limit; busy: shu shaxs hozir yozilmoqda;
# skipped: Telegram DM, bitimni amoCRM oʻzi ochadi.
PENDING, SENT, DUPLICATE, LIMITED, FAILED, BUSY, SKIPPED = (
    "pending", "sent", "duplicate", "limited", "failed", "busy", "skipped",
)


@dataclass(frozen=True)
class Candidate:
    source: str
    name: str
    kind: str = INBOUND
    phone: Optional[str] = None
    username: Optional[str] = None
    external_id: Optional[str] = None
    note: str = ""
    custom_fields: Optional[List[Dict[str, Any]]] = None
    require_sender_match: bool = False


@dataclass(frozen=True)
class WriteResult:
    ok: bool
    state: str
    lead_id: Optional[int] = None
    error: Optional[str] = None
    replayed: bool = False


def normalize_phone(raw: Optional[str]) -> Optional[str]:
    """`+998XXXXXXXXX` yoki None. 9 raqamli mahalliy raqamga 998 qo'shiladi."""
    digits = re.sub(r"\D", "", raw or "")
    if len(digits) == 9:
        digits = "998" + digits
    if len(digits) == 12 and digits.startswith("998"):
        return "+" + digits
    if 10 <= len(digits) <= 15 and not digits.startswith("998"):
        return "+" + digits
    return None


def normalize_username(raw: Optional[str]) -> Optional[str]:
    """Telegram username tozalash (@ belgisiz, kichik harfda)."""
    clean = re.sub(r"[\s@]", "", str(raw or "")).lower()
    clean = clean.replace("'", "").replace("ʻ", "").replace("ʼ", "").replace("`", "")
    if not clean or clean in {"none", "null", "raqamyoq", "usernameyoq", "na", "unknown"}:
        return None
    return clean if len(clean) >= 3 else None


def identity_keys(candidate: Candidate) -> List[str]:
    keys = []
    phone = normalize_phone(candidate.phone)
    if phone:
        keys.append(f"phone:{phone}")
    username = normalize_username(candidate.username)
    if username:
        keys.append(f"user:{username}")
    if candidate.external_id:
        keys.append(f"ext:{candidate.external_id}")
    return keys


def daily_limit() -> int:
    try:
        return max(0, int(os.getenv("HUNTER_DAILY_LIMIT", DEFAULT_DAILY_LIMIT)))
    except ValueError:
        return DEFAULT_DAILY_LIMIT


def retry_state(candidate: Candidate) -> str:
    # The generic queue cannot restore usernames or the sender-only constraint.
    if candidate.require_sender_match or normalize_username(candidate.username):
        return "review"
    return PENDING


class HunterWriter:
    def __init__(self, amocrm: Any, pool: Any):
        self.amocrm = amocrm
        self.pool = pool
        self._ready = False

    async def _sql(self, query: str, params: Optional[list] = None):
        rows = await self.pool.execute(query, params or [])
        await self.pool.commit()
        return rows or []

    async def init(self) -> None:
        if not self._ready:
            for statement in _SCHEMA:
                await self._sql(statement)
            await claims.ensure_schema(self._sql)
            self._ready = True

    async def submit(self, candidate: Candidate) -> WriteResult:
        await self.init()
        return await self._submit(candidate)

    async def _submit(self, candidate: Candidate, attempts: int = 1, *, followup=None) -> WriteResult:
        keys = identity_keys(candidate)
        if not keys:
            return WriteResult(False, FAILED, error="no_phone_or_external_id")
        name = (candidate.name or "").strip() or "Nomsiz"
        phone = normalize_phone(candidate.phone)
        username = normalize_username(candidate.username)
        day = get_local_now().date().isoformat()
        claim = None

        async def log(state, lead_id=None, error=None):
            await self._log(
                candidate, keys[0], name, phone, state, lead_id, error, day, attempts,
                claim=claim if state != BUSY else None,
            )

        from . import hunter_followups as followups
        from .meta_replay import prior_result, submit_checked

        signature = followups.stamp(candidate)

        if candidate.source == "meta_lead_ads" and candidate.external_id:
            prior = await prior_result(self, candidate)
            if prior and prior.ok:
                return prior
        try:
            claim = await self._reserve(keys, stamp=signature)
            if not claim:
                raise claims.LeaseLost
            async with claim:
                result = await submit_checked(
                    self, candidate, attempts, log=log,
                    send=lambda: (followups.deliver(self, candidate, claim, log, followup)
                                  if followup else self._claimed(candidate, claim, log, name, phone, username, day)),
                )
        except claims.LeaseLost:
            return await followups.busy(self, candidate, claim, log, name, phone, day, attempts, signature)
        except claims.UnconfirmedWrite:
            if claim is not None or signature or followup:
                await log("review", error="write_unconfirmed")
            return WriteResult(False, "review", error="write_unconfirmed")
        if result.state == SENT and not result.replayed and candidate.source not in _NO_AUTO_ASSIGN_SOURCES:
            await self._assign(result.lead_id, name, candidate.source)
        return result

    async def _claimed(self, candidate, claim, log, name, phone, username, day):
        from .meta_replay import existing_target

        keys = claim.keys
        is_dm = candidate.source == TELEGRAM_DM
        if not (phone or username or is_dm):
            await log(FAILED, error="no_contact_channel")
            return WriteResult(False, FAILED, error="no_contact_channel")
        pending = retry_state(candidate)
        target, error = await existing_target(self, candidate, phone, keys, is_dm)
        if error:
            await log(pending, error=error)
            return WriteResult(False, pending, error=error)
        if target:
            return await self._append(candidate, claim, target, log)

        if is_dm:
            await log(SKIPPED)
            return WriteResult(True, SKIPPED)

        if candidate.kind != INBOUND and await self._used_today(day) >= daily_limit():
            await log(LIMITED, error="daily_limit")
            return WriteResult(False, LIMITED, error="daily_limit")

        await claim.arm()
        lead_id = await claims.checked_remote(self._create(candidate, name, phone, username))
        if not lead_id:
            await log(pending, error="amocrm_rejected")
            return WriteResult(False, pending, error="amocrm_rejected")
        await self._bind(keys, lead_id, claim)
        await log(SENT, lead_id)
        return WriteResult(True, SENT, lead_id)

    async def _assign(self, lead_id: int, name: str, source: str) -> None:
        """Yangi bitimni ishdagi sotuvchiga beradi. Xato yozuvni buzmaydi."""
        try:
            from src.services.core.leads.assignment import LeadAssigner, assignment_enabled

            if not await assignment_enabled(self.pool):
                return
            await LeadAssigner(self.amocrm, self.pool).assign_new(lead_id, name, source)
        except Exception as exc:
            logger.warning("[HUNTER] lid biriktirilmadi: %s", type(exc).__name__)

    async def _known_lead(self, keys: List[str]) -> Optional[int]:
        from .hunter_identities import binding

        return await binding(self._sql, keys)

    async def _used_today(self, day: str) -> int:
        rows = await self._sql(
            "SELECT COUNT(*) AS n FROM hunter_candidates WHERE day=? AND kind<>? AND state=?",
            [day, INBOUND, SENT],
        )
        return int(rows[0]["n"]) if rows else 0

    async def _reserve(self, keys: List[str], *, stamp=""):
        return await claims.reserve(self._sql, keys, _RESERVATION_TTL_SECONDS, stamp)

    async def _bind(self, keys, lead_id, claim=None):
        if claim is not None:
            return await claim.bind(lead_id)
        await claims.link(self._sql, keys, lead_id, _RESERVATION_TTL_SECONDS)

    async def _append(self, candidate: Candidate, claim, lead_id: int, log) -> WriteResult:
        if candidate.require_sender_match:
            sender = candidate.external_id
            if not sender or await self._known_lead([f"ext:{sender}"]) != lead_id:
                await log(FAILED, lead_id, "unverified_sender")
                return WriteResult(False, FAILED, error="unverified_sender")
        text = f"[Hunter] Yana murojaat: {candidate.source}."
        if candidate.note:
            text += f"\n{candidate.note}"
        await claim.arm()
        added = await claims.checked_remote(
            asyncio.to_thread(self.amocrm.add_lead_note, lead_id, text), note=True,
        )
        if not added:
            state = retry_state(candidate)
            visible = lead_id if state == PENDING else None
            await log(state, visible, "note_failed")
            return WriteResult(False, state, visible, "note_failed")
        await self._bind(claim.keys, lead_id, claim)
        await log(DUPLICATE, lead_id)
        return WriteResult(True, DUPLICATE, lead_id)

    async def _create(self, candidate: Candidate, name: str, phone: Optional[str], username=None):
        tag = f"hunter:{candidate.source}"
        tags = [tag]
        if username:
            tags.append(f"tg:@{username}")
        note = f"[Hunter] Manba: {candidate.source}."
        if username:
            note += f"\nUsername: @{username}"
        if candidate.note:
            note += f"\n{candidate.note}"
        if phone:
            extra = (
                {"reuse_pipeline_id": SALES_PIPELINE_ID}
                if candidate.source in _SALES_ONLY_SOURCES else {}
            )
            lead_id = await self.amocrm.ensure_lead(
                name=name,
                phone=phone,
                note=note,
                pipeline_id=SALES_PIPELINE_ID,
                status_id=SALES_NEW_STATUS_ID,
                custom_fields=candidate.custom_fields,
                **extra,
            )
            if type(lead_id) is int and lead_id > 0 and not await self.amocrm.add_lead_tag(lead_id, tag):
                logger.warning("[HUNTER] teg qoʻyilmadi: lead=%s", lead_id)
        else:
            lead_id = await self.amocrm.create_standalone_lead(
                name=name,
                pipeline_id=SALES_PIPELINE_ID,
                status_id=SALES_NEW_STATUS_ID,
                tags=tags,
                note=note,
                custom_fields=candidate.custom_fields,
            )
        if lead_id is not None and (type(lead_id) is not int or lead_id <= 0):
            raise claims.UnconfirmedWrite
        return lead_id

    async def _log(self, c, key, name, phone, state, lead_id, error, day, attempts=1, *, claim=None) -> None:
        now = int(time.time())
        rows = await self._sql(
            """INSERT INTO hunter_candidates
            (dedup_key, source, kind, name, phone, external_id, custom_fields, note,
             state, lead_id, attempts, error, day, created_at, changed_at)
            SELECT ?,?,?,?,?,?,?,?,?,?,?,?,?,?,?
            WHERE ? IS NULL OR (SELECT count(*) FROM hunter_keys
                WHERE key IN (SELECT value FROM json_each(?)) AND claim_owner IN (?,?))=?
            RETURNING id""",
            [key, c.source, c.kind, name, phone, c.external_id,
             json.dumps(c.custom_fields, ensure_ascii=False) if c.custom_fields else None,
             c.note, state, lead_id, attempts, error, day, now, now,
             claim.owner if claim else None, claim.payload if claim else "[]",
             claim.owner if claim else None, claim.post if claim else None, len(claim.keys) if claim else 0],
        )
        if claim and not rows:
            raise claims.LeaseLost

    async def retry_pending(self, limit: int = 20) -> Dict[str, int]:
        """`pending` nomzodlarni qayta yuboradi. Quiet-hours'da hech narsa qilmaydi."""
        await self.init()
        stats = {"retried": 0, "sent": 0, "failed": 0}
        if is_quiet_hours():
            return stats
        from .hunter_retry import retry_rows

        return await retry_rows(self, limit, stats)

    async def unnotified_failures(self, limit: int = 20) -> List[Dict[str, Any]]:
        await self.init()
        return await self._sql(
            """SELECT id, source, name, phone, error, attempts FROM hunter_candidates
            WHERE state=? AND notified=0 ORDER BY id LIMIT ?""",
            [FAILED, limit],
        )

    async def mark_notified(self, row_ids: List[int]) -> None:
        for row_id in row_ids:
            await self._sql("UPDATE hunter_candidates SET notified=1 WHERE id=?", [row_id])
