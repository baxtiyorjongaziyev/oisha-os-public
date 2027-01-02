"""
Aiogram dispatcher builder and factory functions.
"""
from __future__ import annotations

import logging
from typing import Any, Callable, Optional

from src.services.core.dispatcher.handlers_admin import (
    handle_aiogram_auto_status,
    handle_aiogram_chatid,
    handle_aiogram_command_center,
    handle_aiogram_finance_risks,
    handle_aiogram_oisha_stats,
    handle_aiogram_pause_auto,
    handle_aiogram_project_risks,
    handle_aiogram_resume_auto,
    handle_aiogram_sales_today,
    handle_aiogram_set_mode,
    handle_aiogram_team_capacity,
    handle_aiogram_vps_status,
    handle_aiogram_kreativlar,
)
from src.services.core.dispatcher.handlers_capi import (
    handle_aiogram_capi,
    handle_aiogram_capi_callback,
)
from src.services.core.dispatcher.handlers_crm_coach import (
    handle_aiogram_crm_history,
    handle_aiogram_crm_report,
    handle_aiogram_crm_stats,
    handle_aiogram_fear_message,
    handle_aiogram_psychological_coach,
    handle_aiogram_sparring,
)
from src.services.core.dispatcher.inline_search import register_inline_search_handlers

logger = logging.getLogger("AdminAiogramDispatcher")

def build_admin_aiogram_dispatcher(
    *,
    owner_id: int,
    get_role: Callable[[int], Optional[str]],
    get_role_name: Callable[[str], str],
    is_admin: Callable[[int], bool],
    get_today_stats,
    cached_crm_audit: dict,
    get_sales_today_priorities: Optional[Callable[[], Any]] = None,
    get_project_delivery_risks: Optional[Callable[[], Any]] = None,
    get_finance_project_risks: Optional[Callable[[], Any]] = None,
    get_team_capacity: Optional[Callable[[], Any]] = None,
    get_command_center: Optional[Callable[[], Any]] = None,
    get_amocrm_client: Optional[Callable[[], Any]] = None,
    perform_global_lookup: Optional[Callable[[str], Any]] = None,
    db: Any = None,
) -> Any:
    from aiogram import Dispatcher, F

    dp = Dispatcher()
    from src.handlers.delegation import register as register_delegation
    from src.services.core.dispatcher.handlers_codex import register_codex_handlers
    from src.services.core.dispatcher.handlers_pm import register_pm_handlers

    register_codex_handlers(dp, owner_id)
    register_pm_handlers(dp, owner_id)
    register_delegation(dp, lambda uid: uid == owner_id or is_admin(uid))
    from src.handlers.oisha_mood import register_oisha_mood_handlers

    # "Oisha, kayfiyating qanday?" boshqa matn handlerlariga (Hamroh, legacy) yetmasin.
    register_oisha_mood_handlers(dp)

    @dp.message(F.text.regexp(r"(?i)^/gdrive_connect$"))
    async def _connect_gdrive(message: Any) -> None:
        """Only the Telegram owner may begin the personal Drive OAuth grant."""
        sender = getattr(message, "from_user", None)
        chat = getattr(message, "chat", None)
        if (
            not owner_id or not sender or not chat
            or int(sender.id) != int(owner_id)
            or int(chat.id) != int(owner_id)
            or getattr(chat, "type", "") != "private"
        ):
            await message.answer("Google Drive ulanishi faqat rahbarning shaxsiy chatida ishlaydi.")
            return
        from src.services.core.crm.drive_oauth_onboarding import issue_owner_link

        try:
            url = await issue_owner_link()
        except RuntimeError:
            await message.answer(
                "Google OAuth web client sozlanmagan. OAuth client ID/secret "
                "va callback URL ni serverda sozlash kerak."
            )
            return
        except Exception:
            logger.exception("Owner Drive OAuth ticket issue failed")
            await message.answer("Ulanish havolasini yaratib boʻlmadi. Server logini tekshiring.")
            return
        await message.answer(
            "Google Drive hisobingizni ulash uchun ushbu bir martalik "
            "havolani oching (10 daqiqa amal qiladi):\n" + url,
            disable_web_page_preview=True,
        )

    @dp.message(F.text.regexp(r"(?i)^/chatid"))
    async def _chatid(message: Any) -> None:
        await handle_aiogram_chatid(message)


    @dp.message(F.text.regexp(r"(?i)^/oisha_stats"))
    async def _stats(message: Any) -> None:
        await handle_aiogram_oisha_stats(
            message,
            is_admin=is_admin,
            get_today_stats=get_today_stats,
            cached_crm_audit=cached_crm_audit,
        )

    @dp.message(F.text.regexp(r"(?i)^/(sales_today|bugun_sotuv|kimga_qongiroq)"))
    async def _sales_today(message: Any) -> None:
        await handle_aiogram_sales_today(
            message,
            is_admin=is_admin,
            get_sales_today_priorities=get_sales_today_priorities,
        )

    @dp.message(F.text.regexp(r"(?i)^/(project_risks|loyiha_risk|deadline_risk)"))
    async def _project_risks(message: Any) -> None:
        await handle_aiogram_project_risks(
            message,
            is_admin=is_admin,
            get_project_delivery_risks=get_project_delivery_risks,
        )

    @dp.message(F.text.regexp(r"(?i)^/(finance_risks|moliya_risk|pul_risk)"))
    async def _finance_risks(message: Any) -> None:
        await handle_aiogram_finance_risks(
            message,
            is_admin=is_admin,
            get_finance_project_risks=get_finance_project_risks,
        )

    @dp.message(F.text.regexp(r"(?i)^/(team_capacity|jamoa_yuklama|bandlik)"))
    async def _team_capacity(message: Any) -> None:
        await handle_aiogram_team_capacity(
            message,
            is_admin=is_admin,
            get_team_capacity=get_team_capacity,
        )

    @dp.message(F.text.regexp(r"(?i)^/(command_center|oisha_center|biznes_markaz)"))
    async def _command_center(message: Any) -> None:
        await handle_aiogram_command_center(
            message,
            is_admin=is_admin,
            get_command_center=get_command_center,
        )

    @dp.message(F.text.regexp(r"(?i)^/(kreativ|kreativlar|creative|creatives)"))
    async def _kreativlar(message: Any) -> None:
        await handle_aiogram_kreativlar(message, is_admin=is_admin)

    @dp.message(F.text.regexp(r"(?i)^/(capi|targetolog|target|capi_status)"))
    async def _capi(message: Any) -> None:
        await handle_aiogram_capi(message, is_admin=is_admin)

    @dp.callback_query(F.data.startswith("capi:"))
    async def _capi_callback(query: Any) -> None:
        await handle_aiogram_capi_callback(query, is_admin=is_admin)

    @dp.message(F.text.regexp(r"(?i)^/vps_status"))
    async def _vps_status(message: Any) -> None:
        await handle_aiogram_vps_status(message, is_admin=is_admin)

    @dp.message(F.text.regexp(r"(?i)^/auto_status"))
    async def _auto_status(message: Any) -> None:
        await handle_aiogram_auto_status(message, is_admin=is_admin, db=db)

    @dp.message(F.text.regexp(r"(?i)^/pause_auto"))
    async def _pause_auto(message: Any) -> None:
        await handle_aiogram_pause_auto(message, is_admin=is_admin, db=db)

    @dp.message(F.text.regexp(r"(?i)^/resume_auto"))
    async def _resume_auto(message: Any) -> None:
        await handle_aiogram_resume_auto(message, is_admin=is_admin, db=db)

    @dp.message(F.text.regexp(r"(?i)^/set_mode"))
    async def _set_mode(message: Any) -> None:
        await handle_aiogram_set_mode(message, is_admin=is_admin, db=db)

    @dp.message(F.text.regexp(r"(?i)^/(report|crm_report|kunlik_hisobot)$"))
    async def _crm_report(message: Any) -> None:
        await handle_aiogram_crm_report(
            message,
            is_admin=is_admin,
            get_amocrm_client=get_amocrm_client,
        )

    @dp.message(F.text.regexp(r"(?i)^/(stats|statistika)$"))
    async def _crm_stats(message: Any) -> None:
        await handle_aiogram_crm_stats(
            message,
            is_admin=is_admin,
            get_amocrm_client=get_amocrm_client,
        )

    @dp.message(F.text.regexp(r"(?i)^/(history|tarix)$"))
    async def _crm_history(message: Any) -> None:
        await handle_aiogram_crm_history(
            message,
            is_admin=is_admin,
        )

    @dp.message(F.text.regexp(r"(?i)^/(coach|psixolog|ruhiyat|qorquv|call_prep|pm_coach)"))
    async def _coach_cmd(message: Any) -> None:
        await handle_aiogram_psychological_coach(
            message,
            is_admin=is_admin,
        )

    @dp.message(F.text.regexp(r"(?i)^/sparring"))
    async def _sparring_cmd(message: Any) -> None:
        await handle_aiogram_sparring(
            message,
            is_admin=is_admin,
        )

    @dp.message(F.text.regexp(r"(?i)(telefon qilishga qo.rq|qilsam nima bo.ladi|telefon qilolmay|rad etsa nima|kechikishni qanday ayt|uyalyapman)"))
    async def _fear_trigger(message: Any) -> None:
        await handle_aiogram_fear_message(
            message,
            is_admin=is_admin,
        )

    from src.services.core.dispatcher.handlers_address import register_address_handlers

    # Xodim "menga X deb murojaat qil" desa: boshqa matn handlerlaridan oldin.
    register_address_handlers(dp)

    from src.services.core.dispatcher.handlers_lead_owner import register_lead_owner_handlers

    # Telefon-qidiruv handleridan oldin: "998... kimning lidi" shu yerga tushsin.
    register_lead_owner_handlers(
        dp, is_admin=is_admin, get_amocrm_client=get_amocrm_client, db=db
    )

    from src.services.core.dispatcher.handlers_staff import register_staff_handlers

    # Telefon-qidiruvdan oldin: "... ishga kirdi, +998..." xodim buyrugʻiga tushsin.
    register_staff_handlers(dp, owner_id=owner_id)

    if perform_global_lookup is not None:
        register_inline_search_handlers(
            dp,
            is_admin=is_admin,
            perform_global_lookup=perform_global_lookup,
            db=db,
        )

    from src.services.core.dispatcher.handlers_attendance import register_attendance_handlers

    from src.services.core.dispatcher.handlers_web_auth import register_web_auth_handlers
    if db is not None:
        from src.handlers.finance_receipt import register_finance_receipt_handlers

        # Davomatdan oldin: uning F.photo handleri rasmni keyingi handlerlarga oʻtkazmaydi.
        register_finance_receipt_handlers(dp, db=db)
    register_attendance_handlers(dp)
    from src.services.core.dispatcher.handlers_connect import register_connect_handlers
    register_connect_handlers(dp)
    register_web_auth_handlers(dp, db=db, is_admin=is_admin)
    from src.services.core.crm.drive_delete_approvals import register_crm_drive_approval_handlers
    register_crm_drive_approval_handlers(dp, owner_id=owner_id)
    return dp


def maybe_build_admin_aiogram_dispatcher(
    *,
    enabled: bool,
    owner_id: int,
    get_role: Callable[[int], Optional[str]],
    get_role_name: Callable[[str], str],
    is_admin: Callable[[int], bool],
    get_today_stats,
    cached_crm_audit: dict,
    get_sales_today_priorities: Optional[Callable[[], Any]] = None,
    get_project_delivery_risks: Optional[Callable[[], Any]] = None,
    get_finance_project_risks: Optional[Callable[[], Any]] = None,
    get_team_capacity: Optional[Callable[[], Any]] = None,
    get_command_center: Optional[Callable[[], Any]] = None,
    get_amocrm_client: Optional[Callable[[], Any]] = None,
    perform_global_lookup: Optional[Callable[[str], Any]] = None,
    db: Any = None,
) -> Any:
    if not enabled:
        return None
    return build_admin_aiogram_dispatcher(
        owner_id=owner_id,
        get_role=get_role,
        get_role_name=get_role_name,
        is_admin=is_admin,
        get_today_stats=get_today_stats,
        cached_crm_audit=cached_crm_audit,
        get_sales_today_priorities=get_sales_today_priorities,
        get_project_delivery_risks=get_project_delivery_risks,
        get_finance_project_risks=get_finance_project_risks,
        get_team_capacity=get_team_capacity,
        get_command_center=get_command_center,
        get_amocrm_client=get_amocrm_client,
        perform_global_lookup=perform_global_lookup,
        db=db,
    )

