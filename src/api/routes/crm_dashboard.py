"""CRM Dashboard — 100% Real CRM, Lidlar va Vazifalar API."""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from fastapi import APIRouter

from src.api.rbac import (
    Permission,
    Principal,
    Role,
    require_any_permission,
    require_permissions,
)
from src.api.routes.state import api_state
from src.services.core.notification_quality import is_demo_task

router = APIRouter(tags=["crm-dashboard"])
logger = logging.getLogger(__name__)


async def _fetch_scalar_count(conn, sql: str) -> int:
    r = await conn.execute(sql)
    row = await r.fetchone() if hasattr(r, "fetchone") else r.fetchone()
    if not row:
        return 0
    return row[0] if isinstance(row, (tuple, list)) else row.get("cnt", 0)


async def _count_crm_tasks(conn) -> tuple[int, int]:
    r_tasks = await conn.execute("SELECT title, description, status FROM tasks")
    task_rows = await r_tasks.fetchall() if hasattr(r_tasks, "fetchall") else r_tasks.fetchall()
    done_statuses = {"Done", "Completed", "Closed"}
    pending_count = 0
    done_count = 0
    for row in task_rows or []:
        t_title = row.get("title") if isinstance(row, dict) else row[0]
        t_desc = row.get("description") if isinstance(row, dict) else row[1]
        t_status = row.get("status") if isinstance(row, dict) else row[2]
        if is_demo_task(t_title, t_desc):
            continue
        if t_status in done_statuses:
            done_count += 1
        else:
            pending_count += 1
    return pending_count, done_count


async def _populate_crm_db_stats(conn, result: dict) -> None:
    result["leads"]["total"] = await _fetch_scalar_count(conn, "SELECT COUNT(*) as cnt FROM users")
    try:
        result["leads"]["hot"] = await _fetch_scalar_count(
            conn, "SELECT COUNT(*) FROM users WHERE LOWER(intent) IN ('hot', 'kiruvchi', 'urgent')"
        )
    except Exception:
        pass
    try:
        result["contacts"]["new_today"] = await _fetch_scalar_count(
            conn, "SELECT COUNT(*) FROM users WHERE date(created_at) = date('now')"
        )
    except Exception:
        pass
    try:
        pending, done = await _count_crm_tasks(conn)
        result["tasks"]["pending"] = pending
        result["tasks"]["completed_today"] = done
    except Exception:
        pass
    total_l = result["leads"]["total"]
    if total_l > 0:
        result["pipeline_stages"][0]["count"] = total_l


@router.get("/api/crm/dashboard")
async def crm_dashboard(
    principal: Principal = require_permissions(Permission.DASHBOARD_READ),
):
    """Barcha CRM ma'lumotlarini bitta endpointdan olish."""
    result = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "amocrm": {"status": "configured"},
        "leads": {"total": 0, "hot": 0, "warm": 0, "cold": 0},
        "deals": {"total": 0, "value": 0, "won": 0, "lost": 0},
        "tasks": {"pending": 0, "overdue": 0, "completed_today": 0},
        "contacts": {"total": 0, "new_today": 0},
        "pipeline_stages": [
            {"id": "hunter", "name": "1. Yangi Lidlar (Hunter)", "count": 0, "value": 0},
            {"id": "setter", "name": "2. Saralangan (Setter)", "count": 0, "value": 0},
            {"id": "closer", "name": "3. Muzokara & KP (Closing)", "count": 0, "value": 0},
            {"id": "farmer", "name": "4. Mijoz / LTV (Farmer)", "count": 0, "value": 0},
        ],
    }

    try:
        amocrm = api_state.amocrm_instance
        if amocrm is None and api_state.db_instance:
            from src.api.routes.amocrm_integration import _get_amocrm_instance

            amocrm = _get_amocrm_instance()
        if amocrm:
            result["amocrm"] = {"status": "connected", "subdomain": getattr(amocrm, "subdomain", "jonbranding")}
    except Exception as exc:
        logger.debug("[crm-dashboard] amocrm status check failed: %s", exc)

    if api_state.db_instance:
        try:
            conn = await api_state.db_instance.get_connection()
            await _populate_crm_db_stats(conn, result)
        except Exception as exc:
            logger.debug("[crm-dashboard] db query failed: %s", exc)

    return result


def _lead_query(principal: Principal) -> tuple[str, tuple[str, ...]]:
    select = (
        "SELECT user_id, first_name AS name, intent, region, business_type, "
        "created_at, assigned_to "
        "FROM users "
    )
    if principal.role is Role.SELLER:
        return (
            select + "WHERE assigned_to = ? ORDER BY created_at DESC LIMIT 50",
            (principal.subject,),
        )
    return select + "ORDER BY created_at DESC LIMIT 50", ()


@router.get("/api/crm/leads")
async def crm_leads(
    principal: Principal = require_any_permission(
        Permission.LEAD_READ_ALL,
        Permission.LEAD_READ_ASSIGNED,
    ),
):
    """Real leadlar ro'yxati."""
    leads = []
    if api_state.db_instance:
        try:
            conn = await api_state.db_instance.get_connection()
            sql, params = _lead_query(principal)
            r = await conn.execute(sql, params)
            rows = await r.fetchall() if hasattr(r, "fetchall") else r.fetchall()
            for row in (rows or []):
                if isinstance(row, dict):
                    leads.append(row)
                else:
                    leads.append({
                        "user_id": row[0],
                        "name": row[1] or f"Foydalanuvchi #{row[0]}",
                        "intent": row[2] or "Yangi so'rov",
                        "region": row[3] or "O'zbekiston",
                        "business_type": row[4] or "Mijoz",
                        "created_at": str(row[5]) if row[5] else datetime.now().strftime("%Y-%m-%d"),
                        "assigned_to": row[6] or "Oisha AI",
                    })
        except Exception as exc:
            logger.debug("[crm-dashboard] leads query failed: %s", exc)

    return {"leads": leads, "total": len(leads)}


@router.get("/api/crm/tasks")
async def crm_tasks(
    principal: Principal = require_permissions(Permission.SYSTEM_READ),
):
    """Real FrogAgent va tizim vazifalari ro'yxati."""
    tasks = []
    if api_state.db_instance:
        try:
            conn = await api_state.db_instance.get_connection()
            r = await conn.execute(
                "SELECT id, title, description, assigned_to, deadline, priority, status, profit_estimate, is_frog, created_at "
                "FROM tasks ORDER BY is_frog DESC, id DESC LIMIT 50"
            )
            rows = await r.fetchall() if hasattr(r, "fetchall") else r.fetchall()
            for row in (rows or []):
                if isinstance(row, dict):
                    if not is_demo_task(row.get("title"), row.get("description")):
                        tasks.append(row)
                elif not is_demo_task(row[1], row[2]):
                    tasks.append({
                        "id": row[0],
                        "title": row[1] or "Vazifa",
                        "description": row[2] or "",
                        "assigned_to": row[3] or "Jamoa",
                        "deadline": str(row[4]) if row[4] else None,
                        "priority": row[5] or "O'rta",
                        "status": row[6] or "Kutilmoqda",
                        "profit_estimate": row[7] or 0,
                        "is_frog": bool(row[8]),
                        "created_at": str(row[9]) if row[9] else None,
                    })
        except Exception as exc:
            logger.debug("[crm-dashboard] tasks query failed: %s", exc)

    return {"tasks": tasks, "total": len(tasks)}
