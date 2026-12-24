"""24/7 background worker: Meta Ads spend + AmoCRM revenue attribution.

Har `_INTERVAL_SEC` da ikkita ishni bajaradi:
  1. Meta Ads Insights'dan so'nggi kunlar spend'ini `meta_ad_spend`ga tortadi.
  2. Meta Lead Ads orqali kelgan, hali yakuni noma'lum leadlarning AmoCRM
     holatini (yutdi/yutqazdi/narx) `lead_attribution`ga yozadi.
Ikkalasi ham `MarketingAttributionService.get_performance_data()` uchun manba.
"""
from __future__ import annotations

import asyncio
import datetime
import logging
import os
from src.private_identity import real_id

logger = logging.getLogger("MarketingAttributionScheduler")

_INTERVAL_SEC = int(os.getenv("META_ADS_SYNC_INTERVAL_SEC", "10800"))  # 3 soat


def _send_tg_document(path: str, chat_id: int, topic_id: int | None) -> bool:
    import requests

    from src.schedulers.leadgen_status_reporter import _secret_text
    from src.settings import settings

    token = _secret_text(getattr(settings, "BOT_TOKEN", None)) or os.getenv("BOT_TOKEN", "").strip()
    if not token:
        return False
    data = {"chat_id": chat_id, "caption": "📄 Haftalik marketing hisoboti"}
    if topic_id is not None:
        data["message_thread_id"] = topic_id
    with open(path, "rb") as fh:
        resp = requests.post(
            f"https://api.telegram.org/bot{token}/sendDocument", data=data,
            files={"document": (os.path.basename(path), fh, "application/pdf")}, timeout=60,
        )
    return resp.status_code == 200


async def _run_target_analyst_if_enabled() -> None:
    """Feature-flagged 3-hour Target Analyst + Creative TZ cycle."""
    if os.getenv("TARGET_ANALYST_ENABLED", "0").strip().lower() not in {"1", "true", "yes"}:
        return
    try:
        from src.schedulers.leadgen_status_reporter import _send_tg_message
        from src.services.core.target_analyst.pipeline import run_target_analyst_cycle
        from src.settings import settings

        chat_id = getattr(settings, "MARKETING_REPORT_CHAT_ID", None) or real_id(-1009000001013)
        topic_id = getattr(settings, "MARKETING_REPORT_TOPIC_ID", None) or 42
        date_preset = os.getenv("TARGET_ANALYST_DATE_PRESET", "last_3d").strip() or "last_3d"
        res = await asyncio.to_thread(
            run_target_analyst_cycle,
            date_preset=date_preset,
            send_fn=lambda text: _send_tg_message(text, chat_id, topic_id),
        )
        logger.info(
            "[TARGET ANALYST] ok=%s reason=%s ads=%d crm_matched=%d briefs=%d",
            res.ok, res.reason, len(res.decisions), res.ads_with_crm_match, len(res.briefs),
        )
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.error("[TARGET ANALYST] Sikl xatosi: %s", exc, exc_info=True)


async def marketing_attribution_loop() -> None:
    logger.info("[ADS ATTRIBUTION] Loop started (interval=%ds)", _INTERVAL_SEC)
    await asyncio.sleep(15)

    while True:
        try:
            from src.services.core.marketing.ad_spend_sync import sync_ad_spend
            await sync_ad_spend(days=7)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error("[ADS ATTRIBUTION] Spend sync xatosi: %s", exc, exc_info=True)

        try:
            from src.schedulers.leadgen_status_reporter import _send_tg_message
            from src.services.core.marketing.cpl_monitor import check_and_alert
            from src.settings import settings
            from src.time_utils import get_local_now

            chat_id = getattr(settings, "MARKETING_REPORT_CHAT_ID", None) or real_id(-1009000001013)
            topic_id = getattr(settings, "MARKETING_REPORT_TOPIC_ID", None) or 42
            yesterday = (get_local_now().date() - datetime.timedelta(days=1)).isoformat()
            await asyncio.to_thread(
                check_and_alert, yesterday, lambda text: _send_tg_message(text, chat_id, topic_id),
            )
            from src.services.core.marketing.creative_report import send_weekly_if_due
            await asyncio.to_thread(
                send_weekly_if_due, get_local_now().date(),
                lambda text: _send_tg_message(text, chat_id, topic_id),
                lambda path: _send_tg_document(path, chat_id, topic_id),
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error("[ADS ATTRIBUTION] CPL monitor xatosi: %s", exc, exc_info=True)

        try:
            from src.services.core.marketing.attribution_sync import backfill_campaigns
            from src.services.core.marketing.meta_ads_client import MetaAdsClient
            await asyncio.to_thread(backfill_campaigns, MetaAdsClient().get_ad_campaign)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error("[ADS ATTRIBUTION] Kampaniya backfill xatosi: %s", exc, exc_info=True)

        await _sync_crm()

        await _run_target_analyst_if_enabled()

        try:
            await asyncio.sleep(_INTERVAL_SEC)
        except asyncio.CancelledError:
            logger.info("[ADS ATTRIBUTION] Cancelled")
            break


async def _sync_crm():
    from src.services.core.marketing.marketing_reads import MarketingReads, ReadPaused

    try:
        from src.services.core.instagram.leadgen_router import _amocrm_instance
        from src.services.core.marketing.attribution_sync import sync_attribution_revenue
        from src.services.core.marketing.tez_sync import sync

        reader = MarketingReads(_amocrm_instance())
        result = await sync_attribution_revenue(
            reader, days=90, fresh_seconds=min(900, max(0, _INTERVAL_SEC // 2)),
        )
        logger.info("[ADS ATTRIBUTION] checked=%d updated=%d failed=%d requests=%d limited=%d",
                    result.checked, result.updated, result.failed, reader.requests, reader.limits)
        await sync(reader)
        logger.info("[ADS ATTRIBUTION] CRM stages finished requests=%d limited=%d",
                    reader.requests, reader.limits)
    except ReadPaused as exc:
        logger.warning("[ADS ATTRIBUTION] CRM deferred: %s", exc)
    except Exception as exc:  # noqa: BLE001 - keep independent reporting alive
        logger.warning("[ADS ATTRIBUTION] CRM sync error: %s", type(exc).__name__)
