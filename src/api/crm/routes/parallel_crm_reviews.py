"""Console pages, manager review endpoints, and callback/report routes for Parallel CRM."""
from __future__ import annotations

import logging
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse

from src.api.crm import menu as crm_menu
from src.api.crm.delivery import versioned
from src.api.crm.navigation import same_origin
from src.api.crm.routes import callback_comparison, callback_inbox, parallel_my_tasks
from src.api.rbac import (
    Permission,
    Principal,
    Role,
    has_permission,
    require_any_permission,
    require_permissions,
)
from src.services.core.crm.parallel import custom_fields, runtime, task_edits
from src.services.core.crm.parallel.schema import baseline
from src.services.core.crm.seller_field import SELLER_FIELD_ID

router = APIRouter()
read_access = require_any_permission(Permission.LEAD_READ_ALL, Permission.LEAD_READ_ASSIGNED)
write_access = require_permissions(Permission.LEAD_WRITE)
outcome_access = require_permissions(Permission.LEAD_READ_ASSIGNED, Permission.LEAD_WRITE)
manage_access = require_permissions(Permission.USERS_MANAGE_LIMITED)
templates = Path(__file__).resolve().parent.parent / "templates"
HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}

CHECKS_LINK = '<a class="rail-item" href="/api/crm/parallel/checks">Tekshiruvlar</a>'
SIGNOUT_LINK = '<a class="rail-item" href="/api/auth/signout-everywhere">Chiqish</a>'
CHECKS_HEADING = ("<div><h1>Tekshiruvlar</h1><p>Rahbar uchun nazorat boʻlimlari. "
                  "Sotuvchilar bu sahifani koʻrmaydi.</p></div>")


def _scope(principal):
    enum = runtime.seller_scope(principal)
    return None if enum is None else (SELLER_FIELD_ID, enum)


def _sales_owner(principal):
    return principal.role is Role.OWNER and principal.auth_type in ("session", "trusted_proxy")


def _page(principal, view):
    page = (templates / "parallel_crm.html").read_text(encoding="utf-8")
    if _sales_owner(principal) and _scope(principal) is None:
        page = page.replace("<!-- owner-callbacks -->",
                            """<p><a href="/api/crm/parallel/callbacks">Saytdan qoʻngʻiroq soʻrovlari</a></p>""")
    elif principal.role is Role.SELLER and principal.auth_type == "session":
        page = page.replace("<!-- owner-callbacks -->",
                            """<p><a href="/api/crm/parallel/my-callbacks">Menga biriktirilgan soʻrovlar</a></p>""")
    if has_permission(principal, Permission.USERS_MANAGE_LIMITED):
        page = page.replace("<!-- checks-link -->", CHECKS_LINK)
    page = page.replace("<!-- module-links -->", crm_menu.render(principal))
    if principal.role is Role.OWNER and principal.auth_type == "session":
        page = page.replace("<!-- signout-link -->", SIGNOUT_LINK)
    if view == "checks":
        page = page.replace('<body data-view="board">', '<body data-view="checks">')
        page = page.replace(' active" href="/api/crm/parallel/console" aria-current="page"',
                            '" href="/api/crm/parallel/console"')
        page = page.replace(CHECKS_LINK, CHECKS_LINK.replace('class="rail-item"', 'class="rail-item active"')
                            .replace(' href=', ' aria-current="page" href=', 1))
        page = page.replace("<div><h1>Sotuv doskasi</h1><p>Mijozlar, suhbatlar va keyingi qadamlar bir joyda.</p></div>",
                            CHECKS_HEADING)
        page = page.replace("<title>Oisha CRM</title>", "<title>Oisha CRM — Tekshiruvlar</title>")
    if view == "tasks":
        page = parallel_my_tasks.dress(page)
    return HTMLResponse(versioned(page), headers={**HEADERS, "Content-Security-Policy":
                        "default-src 'self'; script-src 'self'; style-src 'self'; "
                        "img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'"})


@router.get("/console", response_class=HTMLResponse)
async def console(principal: Principal = read_access):
    return _page(principal, "board")


@router.get("/checks", response_class=HTMLResponse)
async def checks(principal: Principal = manage_access):
    return _page(principal, "checks")


@router.get("/tasks", response_class=HTMLResponse)
async def tasks_page(principal: Principal = read_access):
    return _page(principal, "tasks")


async def _manager_review(store, active, *, leads_fresh):
    from src.services.core.crm.parallel import intake_links
    from src.services.core.crm.parallel.intake import meta_delivery_review

    delivery = await meta_delivery_review(store)
    review = {"meta_delivery_missing": delivery.get("missing") if delivery else "both"}
    review["meta_delivery_24h"] = delivery["recent"] if delivery else None
    review["meta_delivery_older"] = delivery["older"] if delivery else None
    review["meta_delivery_oldest_at"] = delivery["oldest_at"] if delivery else None
    review["intake_review"], review["intake_links"] = await intake_links.summary(store, fresh=leads_fresh)
    review["sales_unmapped"] = None
    try:
        review.update(await store.lead_review_counts(active))
    except Exception as exc:
        logging.getLogger(__name__).warning("CRM assignment check failed: %s", type(exc).__name__)
        review["assignment_gaps"] = review["sales_assignment_gaps"] = review["meta_id_overlaps"] = None
    return review


async def validate_lead_patch(store, lead, patch, principal, lead_id):
    """Validate lead edit patch fields and build baseline (including task snapshot)."""
    if "responsible_user_id" in patch:
        if not has_permission(principal, Permission.USERS_MANAGE_LIMITED):
            raise HTTPException(403, "Manager permission required")
        user = await store.get("users", patch["responsible_user_id"])
        if not user or not user.get("rights", {}).get("is_active"):
            raise HTTPException(422, "Inactive or unknown user")
    if "status_id" in patch:
        pipeline = await store.get("pipelines", lead["pipeline_id"])
        stages = (pipeline or {}).get("_embedded", {}).get("statuses", [])
        if patch["status_id"] not in {stage["id"] for stage in stages}:
            raise HTTPException(422, "Bosqich bu voronkaga tegishli emas")
    if "custom_fields" in patch:
        # "Sotuvchi" decides who sees the deal: a seller must not hand it over.
        if custom_fields.sets_seller(patch) and not has_permission(principal, Permission.USERS_MANAGE_LIMITED):
            raise HTTPException(403, "Sotuvchini faqat rahbar oʻzgartiradi")
        try:
            custom_fields.check(patch["custom_fields"], await store.meta("lead_fields"), lead)
        except ValueError as exc:
            raise HTTPException(422, "Maydon qiymati notoʻgʻri yoki uni oʻzgartirib boʻlmaydi") from exc
    base = baseline(lead, patch)
    if "task_update" in patch:
        change = patch["task_update"]
        task = await store.get("tasks", change["id"])
        if not task_edits.open_task(task, lead_id, change["id"]):
            raise HTTPException(409, "Vazifa topilmadi yoki yopilgan. Kartani yangilang.")
        if task.get("updated_at") != change["seen_at"]:
            raise HTTPException(409, "Vazifa yangilangan. Kartani yangilang.")
        base["task"] = task_edits.snapshot(task)
    return base


@router.get("/callbacks", response_class=HTMLResponse)
async def callback_review(
    principal: Principal = read_access,
    before: int | None = Query(None, ge=1, le=2**63 - 1),
    related: int | None = Query(None, ge=1, le=2**63 - 1),
):
    if not _sales_owner(principal) or _scope(principal) is not None:
        raise HTTPException(403, "Owner session required", headers=HEADERS)
    return await callback_inbox.owner_page(before, related)


@router.post("/callbacks/{receipt_id}/assignment")
async def assign_callback(
    receipt_id: int, body: callback_inbox.Change, request: Request, principal: Principal = write_access
):
    if not _sales_owner(principal) or _scope(principal) is not None or principal.path_prefix:
        raise HTTPException(403, "Owner session required", headers=HEADERS)
    if not request.headers.get("origin") or not 0 < receipt_id < 2**63:
        raise HTTPException(403, "Invalid request", headers=HEADERS)
    same_origin(request)
    return await callback_inbox.update(receipt_id, body, principal.subject)


@router.get("/my-callbacks", response_class=HTMLResponse)
async def my_callbacks(principal: Principal = read_access, page: int = Query(1, ge=1, le=100000)):
    if principal.role is not Role.SELLER or principal.auth_type != "session":
        raise HTTPException(403, "Seller session required", headers=HEADERS)
    return await callback_inbox.seller_page(principal.subject, page)


@router.post("/my-callbacks/outcome")
async def outcome(body: callback_inbox.Outcome, request: Request, principal: Principal = outcome_access):
    if principal.role is not Role.SELLER or principal.auth_type != "session" or not request.headers.get("origin"):
        raise HTTPException(403, "Seller session and origin required", headers=HEADERS)
    same_origin(request)
    return await callback_inbox.record_outcome(principal.subject, body)


@router.post("/callbacks/compare")
async def compare_callbacks(body: callback_comparison.Page, request: Request, principal: Principal = read_access):
    if not request.headers.get("origin"):
        raise HTTPException(403, "Origin required", headers=HEADERS)
    same_origin(request)
    return await callback_comparison.compare(principal, body)


@router.get("/sales-plan")
async def sales_plan(principal: Principal = read_access):
    if not _sales_owner(principal) or _scope(principal) is not None:
        raise HTTPException(403, "Owner session required", headers=HEADERS)
    from src.services.core.crm.sales_rnp import owner_overview
    from src.time_utils import get_local_now

    try:
        return JSONResponse(await owner_overview(get_local_now()), headers=HEADERS)
    except Exception as exc:
        raise HTTPException(503, "Sales plan unavailable", headers=HEADERS) from exc


@router.get("/sales-report")
async def sales_report(principal: Principal = read_access):
    if (_scope(principal) is not None or not has_permission(principal, Permission.LEAD_READ_ALL)
            or not has_permission(principal, Permission.USERS_MANAGE_LIMITED)):
        raise HTTPException(403, "Manager access required")
    from src.services.core.sales_analytics.snapshot import (
        SalesUnavailable,
        sales_snapshot,
    )

    try:
        result = await sales_snapshot(manager=True)
    except SalesUnavailable as exc:
        raise HTTPException(503, "Sales report unavailable", headers=HEADERS) from exc
    return JSONResponse(result, headers=HEADERS)


@router.get("/meta-receipts")
async def meta_receipts(principal: Principal = read_access):
    if (_scope(principal) is not None or not has_permission(principal, Permission.LEAD_READ_ALL)
            or not has_permission(principal, Permission.USERS_MANAGE_LIMITED)):
        raise HTTPException(403, "Manager access required")
    from src.services.core.crm.parallel.intake import meta_receipts as compare_receipts

    try:
        result = await compare_receipts(await runtime.get_store())
    except Exception as exc:
        raise HTTPException(503, "Meta review unavailable", headers=HEADERS) from exc
    return JSONResponse(result, headers=HEADERS)
