"""Mijozga javob ketgandan keyin: kelishuv, bekor qilish yoki vaʼda egasi, sotuvchi va amoCRMʼga yetib boradi."""
from __future__ import annotations

import logging
from typing import Any, Dict

from src.services.core.business_reply import drafts, handoff, llm, pricing
from src.services.core.business_reply.sales_wait import AGREED, DEFERRED

logger = logging.getLogger(__name__)


async def after_reply(client: Any, owner_id: int, ctx: Any, text: str, draft: llm.Draft) -> Dict[str, Any]:
    result: Dict[str, Any] = {"status": "sent", "provider": draft.provider}
    if draft.agreed:
        await agreement(client, owner_id, ctx, text, draft)
        return {**result, "agreed": draft.agreed}
    if draft.cancelled:
        await _close(ctx, note=f"❌ Mijoz voz kechdi: {draft.cancelled}")
        await _tell_owner(client, owner_id, ctx, text, draft, f"Mijoz voz kechdi: {draft.cancelled}",
                          f"❌ Kelishuv bekor boʻldi: {draft.cancelled}.", "❌ Mijoz kelishuvdan voz kechdi")
        return {**result, "cancelled": draft.cancelled}
    follow_up = draft.follow_up or ("mijozga keyin javob vaʼda qilindi" if pricing.is_deferral(draft.text) else "")
    if follow_up:
        await _tell_owner(client, owner_id, ctx, text, draft, f"Javob kutyapti. {follow_up}",
                          f"⏳ Oisha javobni keyinga qoldirdi: {follow_up}.", "🔔 Mijoz sizning javobingizni kutyapti")
        await _card(ctx, text, f"{DEFERRED} {follow_up}")
        return {**result, "follow_up": follow_up}
    await _close(ctx, by_oisha=True)
    return result


async def agreement(client: Any, owner_id: int, ctx: Any, text: str, draft: llm.Draft, *, held: str = "") -> None:
    """Mijoz rozi. `held`: tasdiq javobi mijozga ketmagan boʻlsa sababi, sotuvchi oʻzi tasdiqlaydi."""
    from src.services.core.business_reply import automatic

    terms = draft.agreed + (f". Aniqlash kerak: {draft.follow_up}" if draft.follow_up else "")
    note = f"🤝 Oisha mijoz bilan kelishdi: {terms}."
    if held:
        terms = f"{terms} (tasdiq javobi mijozga ketmadi, oʻzingiz yozing)"
        note = f"🤝 Mijoz rozi: {draft.agreed}. Tasdiq javobi yuborilmadi: {held}."
    await _tell_owner(client, owner_id, ctx, text, draft, f"Kelishuv: {terms}", note, "🤝 Mijoz rozi boʻldi")
    order = draft.agreed.replace("menejerga", "buyurtma")  # menejerga topshirilgan mijoz ham buyurtma: kartasi yoʻqolmasin
    if ctx.lead_ids or automatic.eligible(ctx, f"{text}\n{order}"):  # tanish bilan uchrashuv guruhga chiqmaydi
        await _close(ctx, note="🔁 Kelishuv yangilandi, yangi karta chiqadi.")
        await _card(ctx, text, f"{AGREED} {terms}")


async def _tell_owner(client: Any, owner_id: int, ctx: Any, text: str, draft: llm.Draft, task: str, note: str, title: str) -> None:
    from src.services.core.business_reply import handler

    who = (ctx.name or "Mijoz") + (f" (@{ctx.username})" if ctx.username else "")
    try:
        state = await handler._open_amocrm_task(getattr(ctx, "lead_ids", []), f"Telegram: {who}. {task}. Mijoz: {text[:200]}")
        card = drafts.draft_card(ctx, text, draft, f"{note} {state}.")
        await handler._notify_owner(client, owner_id, f"{title}\n\n{card}")
    except Exception:
        logger.exception("[BIZ] egaga xabar yuborilmadi")


async def _close(ctx: Any, **how: Any) -> None:
    try:
        await handoff.resolve(int(ctx.chat_id), **how)
    except Exception:
        logger.warning("[BIZ] sotuv navbati yopilmadi", exc_info=True)


async def _card(ctx: Any, text: str, reason: str) -> None:
    from src.services.core.business_reply import handler

    if not handoff.enabled() or (reason.startswith(DEFERRED) and handler._is_private_matter(reason)):
        return
    try:
        await handoff.schedule(
            int(ctx.chat_id), client_name=str(ctx.name or ""), username=str(ctx.username or ""),
            client_text=text, reason=reason, lead_ids=list(getattr(ctx, "lead_ids", []) or []))
    except Exception:
        logger.exception("[BIZ] kelishuv sotuv navbatiga qoʻyilmadi")
