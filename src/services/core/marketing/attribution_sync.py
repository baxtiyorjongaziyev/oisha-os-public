"""AmoCRM bitim narxi/yakunini `lead_attribution` jadvaliga sinxronlaydi.

`metasell_revenue.py`ning marketing versiyasi: farqi — u faqat qo'ng'iroq
bo'lgan leadlarni qamraydi (`call_analyses`), bu esa Meta Lead Ads orqali
kelgan HAR BIR leadni (qo'ng'iroq bo'ladimi yo'qmi) qamraydi — chunki
kampaniya ROI'si uchun barcha lead kerak, faqat qo'ng'iroq qilinganlari emas.
"""
from __future__ import annotations

import asyncio
import logging
import time
import math
from dataclasses import dataclass
from typing import Any, Callable, Dict, Tuple

from src.services.core.marketing.attribution_store import (
    has_first_touch,
    mark_failed_attempt,
    pending_revenue_sync,
    rows_missing_campaign,
    set_campaign,
    update_revenue,
    update_seller_info,
)
from src.services.core.marketing.seller_metrics import FIRST_TOUCH_EVENT_TYPES, first_touch_ts
from src.services.core.marketing.marketing_reads import MarketingReads, ReadPaused
from src.services.utils.scan_shutdown import scan_checkpoint
from src.time_utils import get_local_now

logger = logging.getLogger(__name__)

STATUS_WON = 142
STATUS_LOST = 143
_REQUEST_DELAY_SECONDS = 0.2


def _to_float(value: Any) -> float | None:
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError):
        return None


async def _notify_capi(lead_id: Any, status_id: Any, price: float | None, leadgen_id: str) -> bool:
    """Meta CAPI (Conversion Leads) — status o'zgarishini Meta'ga qaytarish.

    False — event yuborilmadi va qayta urinish kerak (yozuvni yakunlamaslik uchun).
    """
    try:
        from src.services.core.marketing.meta_capi_triggers import on_amo_status
        result = await on_amo_status(int(lead_id), status_id, price=price, leadgen_id=leadgen_id)
    except Exception as exc:
        logger.warning("[ADS ATTRIBUTION] CAPI yuborilmadi (%s): %s", leadgen_id, type(exc).__name__)
        return False
    return result is None or result.status in {"sent", "duplicate", "disabled"}


def _to_int(value) -> int | None:
    try:
        return int(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


_FIRST_TOUCH_LOOKBACK_SEC = 14 * 86400


async def _fetch_lead_events(amocrm: Any, lead_id: int) -> list:
    import requests

    params = {"filter[entity]": "lead", "filter[entity_id][0]": lead_id, "limit": 100}
    for i, t in enumerate(FIRST_TOUCH_EVENT_TYPES):
        params[f"filter[type][{i}]"] = t
    resp = await amocrm._request_with_auth(
        requests.get, f"{amocrm.base_url}/api/v4/events", params=params, timeout=30,
    )
    if resp.status_code != 200:
        return []
    return (resp.json() or {}).get("_embedded", {}).get("events", [])


async def _sync_seller_info(amocrm: Any, leadgen_id: str, lead_id: int, lead: dict, names: dict) -> None:
    """Mas'ul sotuvchi va birinchi javob vaqtini yozadi (javob topilguncha, 14 kun ichida)."""
    uid = _to_int(lead.get("responsible_user_id"))
    created_ts = _to_int(lead.get("created_at"))
    if uid and uid not in names:
        if isinstance(amocrm, MarketingReads):
            names[uid] = await amocrm.seller_name(uid)
        else:
            names[uid] = await asyncio.to_thread(amocrm.get_user_name, uid)
    touch = None
    if (created_ts and time.time() - created_ts < _FIRST_TOUCH_LOOKBACK_SEC
            and not await asyncio.to_thread(has_first_touch, leadgen_id)):
        touch = first_touch_ts(created_ts, await _fetch_lead_events(amocrm, lead_id))
    await asyncio.to_thread(
        update_seller_info, leadgen_id, uid, names.get(uid, "") if uid else "", created_ts, touch,
    )


@dataclass
class AttributionSyncResult:
    checked: int = 0
    updated: int = 0
    won: int = 0
    lost: int = 0
    still_open: int = 0
    failed: int = 0

    def to_dict(self) -> dict:
        return {
            "checked": self.checked,
            "updated": self.updated,
            "won": self.won,
            "lost": self.lost,
            "still_open": self.still_open,
            "failed": self.failed,
        }


async def _failed(result, leadgen_id, scheduled):
    result.failed += 1
    if scheduled:
        await asyncio.to_thread(mark_failed_attempt, leadgen_id)


async def sync_attribution_revenue(
    amocrm: Any, days: int = 90, limit: int = 200, *, fresh_seconds: int = 0
) -> AttributionSyncResult:
    """Ochiq (lead_won IS NULL) yozuvlarni AmoCRM'dan yangilaydi."""
    result = AttributionSyncResult()
    if amocrm is None:
        return result
    scheduled = isinstance(amocrm, MarketingReads)
    if scheduled:
        pending = await asyncio.to_thread(pending_revenue_sync, days, limit, fresh_seconds)
        amocrm.prepare(pending)
    else:
        pending = await asyncio.to_thread(pending_revenue_sync, days, limit)
    if not pending:
        return result
    from src.services.core.crm.amocrm.leads_query import LeadBatchBlocked

    names: dict = {}
    read = getattr(amocrm, "get_lead_for_batch", amocrm.get_lead)
    denied = 0
    for row in pending:
        scan_checkpoint()
        if result.checked and not scheduled:
            await asyncio.sleep(_REQUEST_DELAY_SECONDS)
        result.checked += 1
        leadgen_id = row["leadgen_id"]
        lead_id = row["lead_id"]
        try:
            lead = await read(int(lead_id))
            denied = 0
        except ReadPaused:
            raise
        except LeadBatchBlocked as exc:
            result.failed += 1
            denied += 1
            if exc.status == 403 and denied == 1:
                continue
            logger.warning("[ADS ATTRIBUTION] Batch paused after HTTP %s", exc.status)
            break
        except Exception as exc:
            denied = 0
            logger.warning("[ADS ATTRIBUTION] Lead unavailable (%s)", type(exc).__name__)
            await _failed(result, leadgen_id, scheduled)
            continue
        if not lead:
            await _failed(result, leadgen_id, scheduled)
            continue
        try:
            await _sync_seller_info(amocrm, leadgen_id, int(lead_id), lead, names)
        except ReadPaused:
            raise
        except Exception as exc:
            logger.warning("[ADS ATTRIBUTION] Seller sync failed (%s)", type(exc).__name__)
        price = _to_float(lead.get("price"))
        status_id = lead.get("status_id")
        if status_id == STATUS_WON:
            won: int | None = 1
            result.won += 1
        elif status_id == STATUS_LOST:
            won = 0
            result.lost += 1
        else:
            won = None
            result.still_open += 1

        if not await _notify_capi(lead_id, status_id, price, leadgen_id) and won is not None:
            # Yakuniy statusni yozmaymiz — keyingi siklda CAPI qayta uriniladi.
            await _failed(result, leadgen_id, scheduled)
            continue

        try:
            await asyncio.to_thread(
                update_revenue, leadgen_id, price, won, get_local_now().isoformat(),
                _to_int(status_id), _to_int(lead.get("loss_reason_id")),
            )
            result.updated += 1
        except Exception as exc:
            await _failed(result, leadgen_id, scheduled)
            logger.warning("[ADS ATTRIBUTION] Revenue save failed (%s)", type(exc).__name__)

    logger.info("[ADS ATTRIBUTION] Sinxronizatsiya: %s", result.to_dict())
    return result


def backfill_campaigns(resolve: Callable[[str], Tuple[str, str]], limit: int = 200) -> int:
    """Kampaniyasi bo'sh lidlarni ad_id orqali to'ldiradi; har ad_id uchun bitta so'rov.

    Topilmagan ad_id'lar keyingi siklda qayta uriniladi (yozuv o'zgarmaydi).
    """
    cache: Dict[str, Tuple[str, str]] = {}
    filled = 0
    for row in rows_missing_campaign(limit):
        ad_id = str(row["ad_id"])
        if ad_id not in cache:
            cache[ad_id] = resolve(ad_id)
        campaign_id, campaign_name = cache[ad_id]
        if campaign_id and set_campaign(row["leadgen_id"], campaign_id, campaign_name, ad_id=ad_id):
            filled += 1
    if filled:
        logger.info("[ADS ATTRIBUTION] Kampaniya tiklandi: %d lid (%d reklama)", filled, len(cache))
    return filled
