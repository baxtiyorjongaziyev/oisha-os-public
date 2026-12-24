"""Seller assignment resolution and missing-phone Telegram/amoCRM notifications."""
from __future__ import annotations

import asyncio
import html
import logging
import os
import time
from typing import Any, Dict, Optional, Tuple

from src.private_identity import real_text
from src.services.core.crm.lead_owner_resolver import _tag_names, canonical_name, owners_from_tags
from src.services.core.crm.phone_hunter.alert_store import (
    AMBIGUOUS_SEND_BACKOFF_SEC,
    get_alert_row,
    mark_task_created,
    record_seller_prompt,
    release_prompt_slot,
    try_claim_prompt_lease,
)
from src.services.core.crm.seller_field import SELLER_FIELD_ID
from src.time_utils import is_quiet_hours

logger = logging.getLogger("OishaPhoneSellerNotify")

UNASSIGNED_SELLER_KEY = "unassigned"

# Live amoCRM enum IDs for field 1559389 ("Sotuvchi") verified 2026-12-03.
_SELLER_ENUM_TO_KEY: Dict[int, str] = {
    1390507: real_text("sigmona"),
    1390509: real_text("tetamura"),
    1390511: real_text("omeganzerin"),
}
_SELLER_KEY_ALIASES: Dict[str, str] = {
    real_text("sigmon"): real_text("sigmona"),
    real_text("sigmona"): real_text("sigmona"),
    real_text("sigmoma"): real_text("sigmona"),
    real_text("omegan"): real_text("omeganzerin"),
    real_text("omeganzerin"): real_text("omeganzerin"),
    real_text("tetamura"): real_text("tetamura"),
    real_text("tetanura"): real_text("tetamura"),
}


def has_populated_seller(lead: Dict[str, Any]) -> bool:
    """True when `lead` already has any populated seller field or owner/seller tag."""
    for field_item in lead.get("custom_fields_values") or []:
        if not isinstance(field_item, dict):
            continue
        fid = int(field_item.get("field_id") or 0)
        fname = str(field_item.get("field_name") or "").strip().lower()
        if fid == SELLER_FIELD_ID or fname in {"sotuvchi", "menejer", "seller"}:
            for val in field_item.get("values") or []:
                if isinstance(val, dict) and (val.get("enum_id") or str(val.get("value") or "").strip()):
                    return True
    for tag in _tag_names(lead):
        low = tag.strip().lower()
        if low.startswith(("sotuvchi:", "menejer:", "seller:", "rep:")):
            return True
    return bool(owners_from_tags(_tag_names(lead)))


def _map_seller_token(raw_val: str) -> Optional[str]:
    low = canonical_name(raw_val).lower()
    if low in _SELLER_KEY_ALIASES:
        return _SELLER_KEY_ALIASES[low]
    from src.services.core.crm.team_roster import find_staff

    staff = find_staff(raw_val)
    if staff and staff.role in {"seller", "admin"}:
        return _SELLER_KEY_ALIASES.get(staff.slug, staff.slug)
    return None


async def resolve_deal_seller(lead: Dict[str, Any], db_pool: Any = None) -> Optional[str]:
    """Return canonical seller key if assigned."""
    for field_item in lead.get("custom_fields_values") or []:
        if not isinstance(field_item, dict):
            continue
        fid = int(field_item.get("field_id") or 0)
        fname = str(field_item.get("field_name") or "").strip().lower()
        if fid != SELLER_FIELD_ID and fname not in {"sotuvchi", "menejer", "seller"}:
            continue
        for val in field_item.get("values") or []:
            if not isinstance(val, dict):
                continue
            enum_id = int(val.get("enum_id") or 0)
            if enum_id in _SELLER_ENUM_TO_KEY:
                return _SELLER_ENUM_TO_KEY[enum_id]
            mapped = _map_seller_token(str(val.get("value") or ""))
            if mapped:
                return mapped

    for owner in owners_from_tags(_tag_names(lead)):
        mapped = _map_seller_token(owner)
        if mapped:
            return mapped

    if db_pool is not None and lead.get("id"):
        try:
            rows = await db_pool.execute(
                "SELECT employee_name FROM lead_assignments WHERE lead_id=? AND state IN ('assigned','working')",
                [int(lead["id"])],
            )
            if rows and rows[0].get("employee_name"):
                return _map_seller_token(str(rows[0]["employee_name"]))
        except Exception:
            pass
    return None


def _resolve_seller_destination(seller_key: str) -> Tuple[int, Optional[int], str, str]:
    """Return `(sales_group_id, topic_id, display_name, @handle)` for `seller_key`."""
    from src.schedulers.remote_staff_checkin_scheduler import SALES_GROUP_ID, get_reps
    from src.services.core.crm.team_roster import find_staff

    staff = find_staff(seller_key)
    from src.services.core.crm.staff_address import address_name, address_name_of

    display_name = address_name_of(staff) if staff else address_name(seller_key, seller_key.capitalize())
    handle = staff.tg_username if (staff and staff.tg_username) else ""
    if handle and not handle.startswith("@"):
        handle = f"@{handle}"

    rep_lookup = real_text("sigmon") if seller_key == real_text("sigmona") else seller_key
    topic_id: Optional[int] = None
    for rep in get_reps():
        r_key = str(rep.get("key") or "").strip().lower()
        if r_key in {rep_lookup, seller_key}:
            raw_topic = rep.get("topic")
            topic_id = int(raw_topic) if raw_topic else None
            if not handle and rep.get("tg"):
                handle = str(rep["tg"])
            break
    return SALES_GROUP_ID, topic_id, display_name, handle


def _resolve_general_destination() -> Tuple[int, Optional[int]]:
    """Return `(sales_group_id, general_topic_id)` for unassigned missing-phone deals."""
    from src.schedulers.remote_staff_checkin_scheduler import SALES_GROUP_ID

    raw_topic = os.getenv("MISSING_PHONE_GENERAL_TOPIC_ID", "").strip()
    if raw_topic.isdigit() and int(raw_topic) > 0:
        return SALES_GROUP_ID, int(raw_topic)
    return SALES_GROUP_ID, None


def _build_missing_phone_prompt_html(
    *,
    lead: Dict[str, Any],
    lead_url: str,
    tg_username: str,
    seller_name: str = "",
    handle: str = "",
) -> str:
    lid = int(lead["id"])
    if seller_name:
        header_target = f"{html.escape(seller_name)} ({html.escape(handle)})" if handle else html.escape(seller_name)
        action_line = (
            "👉 Mijozdan telefon raqamini aniqlashtirib, <b>shu xabarga reply qilib</b> raqamni "
            "(<code>+998...</code>) yozib yuboring — Oisha uni avtomatik amoCRM kontaktiga kiritib qoʻyadi."
        )
    else:
        header_target = "<i>Sotuvchi belgilanmagan</i>"
        action_line = (
            "👉 Kim gaplashgan boʻlsa, amoCRMʼda sotuvchi belgilang yoki <b>shu xabarga reply qilib</b> "
            "raqamni (<code>+998...</code>) yozib yuboring — Oisha uni avtomatik kontaktga kiritib qoʻyadi."
        )
    tg_line = f"• <b>Telegram:</b> @{html.escape(tg_username.lstrip('@'))}\n" if tg_username else ""
    lead_title = html.escape(str(lead.get("name") or f"#{lid}"))
    return (
        f"📞 <b>Telefon raqami yoʻq sdelka</b> — {header_target}\n\n"
        f"• <b>Bitim:</b> <a href=\"{html.escape(lead_url)}\">{lead_title}</a> "
        f"(<code>#{lid}</code>)\n"
        f"{tg_line}\n"
        f"{action_line}"
    )


async def _mark_task_created_safe(db_pool: Any, lead_id: int) -> None:
    try:
        await mark_task_created(db_pool, lead_id)
    except Exception as exc:
        logger.warning("[PHONE-HUNTER] task_created saqlanmadi lead=%s: %s", lead_id, type(exc).__name__)


async def _fetch_open_tasks_strict(crm: Any, lead_id: int) -> Any:
    if hasattr(crm, "_authed_request") and hasattr(crm, "base_url"):
        import requests

        resp = await crm._authed_request(
            requests.get,
            f"{crm.base_url}/api/v4/tasks",
            params={"filter[is_completed]": 0, "filter[entity_type]": "leads", "filter[entity_id]": int(lead_id)},
            timeout=25,
        )
        code = int(getattr(resp, "status_code", 0) or 0) if resp is not None else 0
        if code == 204:
            return []
        if code != 200:
            raise RuntimeError(f"amocrm_tasks_http_{code or 'none'}")
        return (resp.json() or {}).get("_embedded", {}).get("tasks", [])
    return await crm.get_lead_open_tasks(lead_id)


async def _create_crm_task_if_needed(
    *, crm: Any, db_pool: Any, lead_id: int, seller_name: str
) -> None:
    if hasattr(crm, "get_lead_open_tasks") or (hasattr(crm, "_authed_request") and hasattr(crm, "base_url")):
        try:
            open_tasks = await _fetch_open_tasks_strict(crm, lead_id) or []
        except Exception as exc:
            logger.warning("[PHONE-HUNTER] open tasks tekshiruvi xato lead=%s: %s", lead_id, type(exc).__name__)
            return
        if any(
            "telefon raqamini aniqlashtirib" in str(t.get("text") or "").lower()
            for t in open_tasks
            if isinstance(t, dict)
        ):
            await _mark_task_created_safe(db_pool, lead_id)
            return
    due_ts = int(time.time()) + 4 * 3600
    t_text = f"📞 [{seller_name}] Mijozning telefon raqamini aniqlashtirib kontaktga kiriting (bitim #{lead_id})"
    try:
        if await crm.create_task(element_id=lead_id, text=t_text, complete_till=due_ts):
            await _mark_task_created_safe(db_pool, lead_id)
    except Exception as exc:
        logger.warning("[PHONE-HUNTER] vazifa ochilmadi lead=%s: %s", lead_id, type(exc).__name__)


async def _persist_prompt_and_task(
    *,
    crm: Any,
    db_pool: Any,
    lead: Dict[str, Any],
    alert_key: str,
    group_id: int,
    topic_id: Optional[int],
    msg_id: Any,
    tg_username: str,
    seller_name: str,
    task_created: bool,
    create_crm_task: bool,
    claim_token: str = "",
) -> None:
    lid = int(lead["id"])
    will_create_task = bool(create_crm_task and not task_created and hasattr(crm, "create_task"))
    persisted = False
    for attempt in range(2):
        try:
            persisted = await record_seller_prompt(
                db_pool,
                lead_id=lid,
                lead_name=str(lead.get("name") or ""),
                seller_key=alert_key,
                tg_chat_id=group_id,
                tg_topic_id=topic_id,
                prompt_msg_id=int(msg_id) if msg_id else None,
                tg_username=tg_username,
                task_created=task_created,
                claim_token=claim_token,
                keep_lease_sec=60 if will_create_task else 0,
            )
            break
        except Exception as exc:
            logger.warning(
                "[PHONE-HUNTER] prompt saqlanmadi (urinish %d) lead=%s: %s",
                attempt + 1, lid, type(exc).__name__,
            )
            if attempt == 0:
                await asyncio.sleep(0.2)
    if persisted and will_create_task:
        try:
            await _create_crm_task_if_needed(
                crm=crm, db_pool=db_pool, lead_id=lid, seller_name=seller_name
            )
        finally:
            await release_prompt_slot(db_pool, lid, claim_token=claim_token)


async def _dispatch_missing_phone_prompt(
    *,
    bot_runtime: Any,
    crm: Any,
    db_pool: Any,
    lead: Dict[str, Any],
    alert_key: str,
    group_id: int,
    topic_id: Optional[int],
    tg_username: str,
    seller_name: str = "",
    handle: str = "",
    create_crm_task: bool = False,
) -> bool:
    if bot_runtime is None or is_quiet_hours():
        return False
    lid = int(lead["id"])
    existing_row = await get_alert_row(db_pool, lid)
    task_created = bool(existing_row and existing_row.get("task_created"))
    claim_token = await try_claim_prompt_lease(
        db_pool, lead_id=lid, lead_name=str(lead.get("name") or ""), seller_key=alert_key,
        tg_chat_id=group_id, tg_topic_id=topic_id, tg_username=tg_username,
    )
    if not claim_token:
        return False

    subdomain = getattr(crm, "subdomain", "") or "jonbranding"
    msg_html = _build_missing_phone_prompt_html(
        lead=lead,
        lead_url=f"https://{subdomain}.amocrm.ru/leads/detail/{lid}",
        tg_username=tg_username,
        seller_name=seller_name,
        handle=handle,
    )
    try:
        sent = await bot_runtime.send_message(
            group_id, msg_html, parse_mode="html", message_thread_id=topic_id
        )
    except Exception as exc:
        is_ambiguous = isinstance(exc, (TimeoutError, ConnectionError, OSError))
        await release_prompt_slot(
            db_pool,
            lid,
            claim_token=str(claim_token),
            backoff_sec=AMBIGUOUS_SEND_BACKOFF_SEC if is_ambiguous else 0,
        )
        raise

    msg_id = getattr(sent, "message_id", None) or getattr(sent, "id", None)
    await _persist_prompt_and_task(
        crm=crm, db_pool=db_pool, lead=lead, alert_key=alert_key, group_id=group_id,
        topic_id=topic_id, msg_id=msg_id, tg_username=tg_username, seller_name=seller_name,
        task_created=task_created, create_crm_task=create_crm_task, claim_token=str(claim_token),
    )
    return True


async def notify_assigned_seller(
    *,
    bot_runtime: Any,
    crm: Any,
    db_pool: Any,
    lead: Dict[str, Any],
    seller_key: str,
    tg_username: str,
) -> bool:
    """Alert the assigned seller in her Sales topic to clarify and reply with the client's phone."""
    group_id, topic_id, seller_name, handle = _resolve_seller_destination(seller_key)
    return await _dispatch_missing_phone_prompt(
        bot_runtime=bot_runtime,
        crm=crm,
        db_pool=db_pool,
        lead=lead,
        alert_key=seller_key,
        group_id=group_id,
        topic_id=topic_id,
        tg_username=tg_username,
        seller_name=seller_name,
        handle=handle,
        create_crm_task=True,
    )


async def notify_unassigned_missing_phone(
    *,
    bot_runtime: Any,
    crm: Any,
    db_pool: Any,
    lead: Dict[str, Any],
    tg_username: str = "",
) -> bool:
    """Alert the Sales group General topic when a phoneless deal has no assigned seller."""
    group_id, topic_id = _resolve_general_destination()
    return await _dispatch_missing_phone_prompt(
        bot_runtime=bot_runtime,
        crm=crm,
        db_pool=db_pool,
        lead=lead,
        alert_key=UNASSIGNED_SELLER_KEY,
        group_id=group_id,
        topic_id=topic_id,
        tg_username=tg_username,
        create_crm_task=False,
    )
