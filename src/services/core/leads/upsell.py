"""Avtomatik upsell: kirish xizmati sotilgach, keyingi xizmat uchun yangi bitim.

Egasi tanlagan qoida (2026-12-07, variant 1): faqat kirish xizmatlari.
amoCRM «Xizmat» maydoni (1552241) boʻyicha:

- Naming tekshiruv -> Patentlash
- Naming           -> Logo
- Logo             -> Brandbook

Katta xizmat (Firma uslubi, Brandbook, Qadoq dizayn, Patentlash) lidda boʻlsa,
yangi bitim ochilmaydi. Bir lid uchun bitta marta: `upsell_links` jadvali
manba lid ID boʻyicha atomik band qilinadi.

Yangi bitim shu kontaktga ulanadi, «Sotuv» voronkasining «Mazmunli suhbat»
bosqichiga tushadi, eski bitimdan asosiy maydonlar koʻchadi va masʼul
sotuvchiga birinchi qoʻngʻiroq vazifasi qoʻyiladi.

HunterWriter ishlatilmaydi: u telefon boʻyicha dedup qilib, bitimni
«Yangi» bosqichga yozadi; upsell esa shu mijozga ataylab ikkinchi bitim.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Dict, List, Optional

from src.services.core.crm.amocrm_pipeline_config import (
    SALES_PIPELINE_ID,
    SALES_QUALIFICATION_STATUS_ID,
    STATUS_WON,
)

logger = logging.getLogger(__name__)

SERVICE_FIELD_ID = 1552241  # «Xizmat» (multiselect)
NAMING_CHECK, NAMING, LOGO = 1377807, 1377809, 1377811
FIRM_STYLE, BRANDBOOK, PACKAGING, PATENT = 1377813, 1377815, 1377817, 1377819

SERVICE_NAMES = {
    NAMING_CHECK: "Naming tekshiruv",
    NAMING: "Naming",
    LOGO: "Logo",
    FIRM_STYLE: "Firma uslubi",
    BRANDBOOK: "Brandbook",
    PACKAGING: "Qadoq dizayn",
    PATENT: "Patentlash",
}
# Kirish xizmati -> keyingi xizmat. Tartib: bir nechta kirish xizmati boʻlsa,
# roʻyxatda birinchi uchragani (eng ilgari bosqich) tanlanadi.
NEXT_SERVICE = ((LOGO, BRANDBOOK), (NAMING, LOGO), (NAMING_CHECK, PATENT))
BIG_SERVICES = frozenset({FIRM_STYLE, BRANDBOOK, PACKAGING, PATENT})

TARGET_STATUS_ID = SALES_QUALIFICATION_STATUS_ID  # «Mazmunli suhbat»
# Shu vaqtdan oldin yopilgan bitimlar uchun upsell ochilmaydi (ishga tushgan kun).
START_TS = 1796583600  # 2026-12-07 00:00 Asia/Tashkent
LOOKBACK_SECONDS = 3 * 86400
TASK_DUE_SECONDS = 86400
PAGE_SIZE = 250
MAX_PAGES = 20
# Tugallanmagan band qilish shu vaqtdan keyin qayta olinadi.
RESERVATION_TTL_SECONDS = 600
# Eski bitimdan koʻchiriladigan maydonlar (nomi boʻyicha, kichik harfda qidiriladi).
COPY_FIELD_HINTS = ("faoliyat", "manba", "sotuvchi", "telegram", "brend")
BRAND_FIELD_HINT = "brend"
# Upsell bitimining yagona vazifasi shu bilan boshlanadi; auditor uni koʻrsa
# oʻz «Keyingi qadam» vazifasini qoʻymaydi.
UPSELL_TASK_PREFIX = "Birinchi qoʻngʻiroq:"

_SCHEMA = """CREATE TABLE IF NOT EXISTS upsell_links (
    source_lead_id INTEGER PRIMARY KEY,
    new_lead_id INTEGER,
    service TEXT NOT NULL,
    state TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    changed_at INTEGER NOT NULL)"""


def service_enum_ids(lead: Dict[str, Any]) -> List[int]:
    for field in lead.get("custom_fields_values") or []:
        if field.get("field_id") == SERVICE_FIELD_ID:
            return [int(v["enum_id"]) for v in field.get("values") or [] if v.get("enum_id")]
    return []


def next_service(enum_ids: List[int]) -> Optional[int]:
    """Sotilgan xizmatlardan keyingi xizmatni topadi; kerak boʻlmasa None."""
    sold = set(enum_ids)
    if not sold or sold & BIG_SERVICES:
        return None
    for entry, follow in NEXT_SERVICE:
        if entry in sold:
            return follow
    return None


def _field_text(field: Dict[str, Any]) -> str:
    return " ".join(str(v.get("value") or "") for v in field.get("values") or []).strip()


def copied_fields(lead: Dict[str, Any], service: int) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for field in lead.get("custom_fields_values") or []:
        name = str(field.get("field_name") or "").lower()
        if field.get("field_id") == SERVICE_FIELD_ID or not any(h in name for h in COPY_FIELD_HINTS):
            continue
        values = []
        for v in field.get("values") or []:
            if v.get("enum_id"):
                values.append({"enum_id": v["enum_id"]})
            elif v.get("value") not in (None, ""):
                values.append({"value": v["value"]})
        if values:
            out.append({"field_id": field["field_id"], "values": values})
    out.append({"field_id": SERVICE_FIELD_ID, "values": [{"enum_id": service}]})
    return out


def brand_name(lead: Dict[str, Any]) -> str:
    for field in lead.get("custom_fields_values") or []:
        if BRAND_FIELD_HINT in str(field.get("field_name") or "").lower():
            text = _field_text(field)
            if text:
                return text
    return str(lead.get("name") or "Mijoz").strip()


def first_contact_id(lead: Dict[str, Any]) -> Optional[int]:
    contacts = (lead.get("_embedded") or {}).get("contacts") or []
    main = [c for c in contacts if c.get("is_main")] or contacts
    return int(main[0]["id"]) if main else None


class UpsellService:
    def __init__(self, amocrm: Any, pool: Any, clock=time.time):
        self.amocrm = amocrm
        self.pool = pool
        self.clock = clock
        self._ready = False

    async def _sql(self, query: str, params: Optional[list] = None):
        rows = await self.pool.execute(query, params or [])
        await self.pool.commit()
        return rows or []

    async def init(self) -> None:
        if not self._ready:
            await self._sql(_SCHEMA)
            self._ready = True

    async def won_leads(self) -> List[Dict[str, Any]]:
        since = max(START_TS, int(self.clock()) - LOOKBACK_SECONDS)
        out: List[Dict[str, Any]] = []
        for page in range(1, MAX_PAGES + 1):
            batch = await self.amocrm.get_leads(
                status_id=STATUS_WON,
                limit=PAGE_SIZE,
                page=page,
                with_contacts=True,
                **{
                    "filter[statuses][0][pipeline_id]": SALES_PIPELINE_ID,
                    "filter[closed_at][from]": since,
                },
            )
            out.extend(batch or [])
            if len(batch or []) < PAGE_SIZE:
                break
        return out

    async def find_existing(self, name: str) -> Optional[int]:
        """Oldingi urinishda ochilgan, lekin javobi yoʻqolgan bitimni topadi."""
        rows = await self.amocrm.get_leads(
            limit=50, query=name, **{"filter[pipeline_id]": SALES_PIPELINE_ID}
        )
        for row in rows or []:
            if str(row.get("name") or "").strip() == name and row.get("id"):
                return int(row["id"])
        return None

    async def run_once(self) -> Dict[str, int]:
        await self.init()
        stats = {"checked": 0, "created": 0, "skipped": 0, "failed": 0}
        for lead in await self.won_leads():
            stats["checked"] += 1
            result = await self.process(lead)
            stats[result] = stats.get(result, 0) + 1
        return stats

    async def process(self, lead: Dict[str, Any]) -> str:
        if lead.get("status_id") != STATUS_WON or lead.get("pipeline_id") != SALES_PIPELINE_ID:
            return "skipped"
        if int(lead.get("closed_at") or 0) < START_TS:
            return "skipped"
        service = next_service(service_enum_ids(lead))
        contact_id = first_contact_id(lead)
        if service is None or contact_id is None:
            return "skipped"
        source_id = int(lead["id"])
        if not await self._reserve(source_id, service):
            return "skipped"
        name = f"{brand_name(lead)} — {SERVICE_NAMES[service]} (davomi)"
        if await self._attempted(source_id):
            # Oldingi urinish natijasi nomaʼlum: avval amoCRMʼdan qidiramiz.
            existing = await self.find_existing(name)
            if existing:
                await self._done(source_id, existing)
                logger.info("[UPSELL] %s -> %s (mavjud bitim topildi)", source_id, existing)
                return "skipped"
        await self._sql(
            "UPDATE upsell_links SET state='attempted', changed_at=? WHERE source_lead_id=?",
            [int(self.clock()), source_id],
        )
        new_id = await asyncio.to_thread(
            self.amocrm.create_lead_for_contact,
            contact_id=contact_id,
            lead_name=name,
            pipeline_id=SALES_PIPELINE_ID,
            status_id=TARGET_STATUS_ID,
            custom_fields=copied_fields(lead, service),
        )
        if not new_id:
            # Natija nomaʼlum boʻlishi mumkin: band qilish qoladi, keyingi
            # aylanishda avval mavjud bitim qidiriladi, keyin qayta urinadi.
            logger.warning("[UPSELL] bitim ochilmadi: source=%s", source_id)
            return "failed"
        new_id = int(new_id)
        await self._done(source_id, new_id)
        await self._finish(lead, source_id, new_id, service)
        logger.info("[UPSELL] %s -> %s (%s)", source_id, new_id, SERVICE_NAMES[service])
        return "created"

    async def _finish(self, lead: Dict[str, Any], source_id: int, new_id: int, service: int) -> None:
        """Masʼul, izoh va vazifa. Xato boʻlsa ham bitim qoladi."""
        responsible = lead.get("responsible_user_id")
        sold = ", ".join(SERVICE_NAMES.get(i, str(i)) for i in service_enum_ids(lead))
        try:
            if responsible:
                await asyncio.to_thread(self.amocrm.update_lead_responsible, new_id, int(responsible))
            await asyncio.to_thread(
                self.amocrm.add_lead_note,
                new_id,
                f"[Upsell] Avtomatik ochildi. Oldingi bitim #{source_id} ({sold}) sotildi."
                f" Keyingi xizmat: {SERVICE_NAMES[service]}.",
            )
            await asyncio.to_thread(
                self.amocrm.add_lead_note,
                source_id,
                f"[Upsell] Keyingi xizmat uchun yangi bitim ochildi: #{new_id} ({SERVICE_NAMES[service]}).",
            )
            await self.amocrm.create_task(
                new_id,
                f"{UPSELL_TASK_PREFIX} {SERVICE_NAMES[service]} taklifi (oldingi bitim #{source_id})",
                int(self.clock()) + TASK_DUE_SECONDS,
                int(responsible) if responsible else None,
            )
        except Exception as exc:
            logger.warning("[UPSELL] yakuniy qadam xatosi lead=%s: %s", new_id, type(exc).__name__)

    async def _done(self, source_id: int, new_id: int) -> None:
        await self._sql(
            "UPDATE upsell_links SET new_lead_id=?, state='done', changed_at=? WHERE source_lead_id=?",
            [new_id, int(self.clock()), source_id],
        )

    async def _attempted(self, source_id: int) -> bool:
        rows = await self._sql("SELECT state FROM upsell_links WHERE source_lead_id=?", [source_id])
        return bool(rows) and rows[0]["state"] == "attempted"

    async def _reserve(self, source_id: int, service: int) -> bool:
        """Yangi yoki tugallanmagan (TTL oʻtgan) yozuvni atomik egallaydi."""
        now = int(self.clock())
        rows = await self._sql(
            """INSERT INTO upsell_links(source_lead_id, new_lead_id, service, state, created_at, changed_at)
            VALUES (?, NULL, ?, 'reserved', ?, ?)
            ON CONFLICT(source_lead_id) DO UPDATE SET changed_at=excluded.changed_at
            WHERE upsell_links.state<>'done' AND upsell_links.changed_at<?
            RETURNING source_lead_id""",
            [source_id, SERVICE_NAMES[service], now, now, now - RESERVATION_TTL_SECONDS],
        )
        return bool(rows)


def has_open_upsell_task(tasks) -> bool:
    """Bitimda upsellning ochiq «birinchi qoʻngʻiroq» vazifasi bormi."""
    return any(
        not t.get("is_completed") and str(t.get("text") or "").startswith(UPSELL_TASK_PREFIX)
        for t in tasks or []
    )
