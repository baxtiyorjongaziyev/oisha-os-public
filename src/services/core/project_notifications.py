"""Telegram destination for internal project broadcasts."""
from __future__ import annotations

import asyncio
from typing import Any


def project_destination() -> tuple[int, int | None]:
    from src import config

    # config already resolves missing or CRM-colliding project IDs.
    group = config.PROJECTS_GROUP_ID
    topic = config.PROJECTS_TOPIC_ID
    if not group or group >= 0 or group in (
        config.CRM_GROUP_ID, getattr(config.settings, "HISOBCHI_FINANCE_GROUP_ID", None)
    ):
        raise ValueError("Invalid projects group")
    return group, topic if topic and topic > 1 else None


async def send_project_message(bot: Any, text: str) -> None:
    group, topic = project_destination()
    kwargs = {"message_thread_id": topic} if topic else {}
    await bot.send_message(group, text, **kwargs)


async def send_overdue_reminder(bot: Any, airtable: Any) -> None:
    overdue = await asyncio.to_thread(airtable.get_overdue_projects, require_complete=True)
    if not overdue:
        return
    await send_project_message(
        bot,
        "Xayrli tong, jamoa! ☀️\n"
        f"Airtable boʻyicha {len(overdue)} ta loyihaning muddati oʻtgan.\n"
        "Bugun har birimiz oʻzimiz masʼul boʻlgan loyihalarni koʻrib chiqaylik. "
        "Qayerda kechikdik, nimani oldinroq qilishimiz mumkin edi?\n"
        "Ertaga shu xatoni takrorlamaslik uchun bugun bittadan aniq qadam belgilaylik.",
    )
