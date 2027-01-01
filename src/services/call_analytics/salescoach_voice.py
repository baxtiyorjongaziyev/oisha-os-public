"""Mijoz suhbati ovozini SalesCoachʼga yuborish; shaxsiy va jamoa suhbati yuborilmaydi."""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, Set

logger = logging.getLogger(__name__)

VOICE_KEY = "_voice"  # ovoz yozish qarori chiqquncha tahlil bilan birga turadi

_uploads: Set["asyncio.Task[Any]"] = set()  # havola saqlanmasa, yuklash yarim yoʻlda yoʻqolishi mumkin


class SalesCoachVoiceMixin:
    def _release_voice(self, analysis: Dict[str, Any], flags: Dict[str, bool]) -> None:
        voice = analysis.pop(VOICE_KEY, None)
        if voice and not flags.get("card_only"):
            self._queue_salescoach_voice(*voice)

    def _queue_salescoach_voice(self, audio_bytes: bytes, phone: str, mime_type: str) -> None:
        try:
            from src.services.core.salescoach_sync import get_salescoach_sync
            salescoach = get_salescoach_sync()
            if salescoach.enabled:
                task = asyncio.create_task(
                    salescoach.upload_voice(
                        audio_bytes=audio_bytes,
                        customer_phone=phone,
                        content_type=mime_type,
                        ext=mime_type.split("/")[-1] if "/" in mime_type else "ogg",
                    )
                )
                _uploads.add(task)
                task.add_done_callback(_uploads.discard)
        except Exception as exc:
            logger.warning("[CALL] Failed to queue audio for SalesCoach AI: %s", exc)
