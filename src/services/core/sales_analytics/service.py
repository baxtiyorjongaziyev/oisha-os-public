"""Read-only Oisha sales reports. Delivery uses existing configured destinations."""
from __future__ import annotations

from .funnel import PipelineFunnelMixin
from .scorecard import ManagerScorecardMixin
from .snapshot import sales_snapshot
from .stagnation import StagnationAlertMixin


class SalesAnalytics(ManagerScorecardMixin, StagnationAlertMixin, PipelineFunnelMixin):
    def __init__(self, amocrm_sync=None, db=None, bot=None):
        self.bot = bot

    async def send_scorecard(self, chat_id: int, thread_id: int | None = None):
        return await self._send_report(chat_id, self.generate_manager_scorecard(await sales_snapshot()), thread_id)

    async def send_stagnation_alert(self, chat_id: int, thread_id: int | None = None):
        alert = self.generate_stagnation_alert(await sales_snapshot())
        return await self._send_report(chat_id, alert, thread_id) if alert else "no_alert"

    async def send_funnel_report(self, chat_id: int, thread_id: int | None = None):
        return await self._send_report(chat_id, self.generate_pipeline_funnel(await sales_snapshot()), thread_id)

    async def _send_report(self, chat_id: int, text: str, thread_id: int | None = None):
        if not self.bot or not text:
            return "unconfigured"
        from src.services.core.tool_adapters import send_group_message_with_fallback

        message = await send_group_message_with_fallback(
            self.bot, chat_id=chat_id, text=text, parse_mode="HTML", thread_id=thread_id,
            allow_userbot_fallback=True, access_errors_only=True,
        )
        receipt = getattr(message, "message_id", None) or getattr(message, "id", None)
        return "done" if type(receipt) is int and receipt > 0 else "unconfirmed"


SalesAnalyticsService = SalesAnalytics
