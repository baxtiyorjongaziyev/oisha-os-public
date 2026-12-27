"""Authenticated Oisha CRM console, mirror reads and explicit operator edits."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, Field

from src.api.crm import menu as crm_menu
from src.api.crm.delivery import asset_cache, packed_json, versioned
from src.api.crm.lead_create import NewLead, create_lead, normalize_lead_phone
from src.api.crm.navigation import same_origin
from src.api.crm.routes import (
    callback_comparison,
    callback_inbox,
    parallel_calls,
    parallel_chats,
    parallel_contacts,
    parallel_deliveries,
    parallel_my_tasks,
    parallel_tasks,
    parallel_unsorted,
)
from src.api.rbac import (
    Permission,
    Principal,
    Role,
    has_permission,
    require_any_permission,
    require_permissions,
)
from src.services.core.crm.parallel import (
    assignment_review,
    board_cards,
    contact_edits,
    contact_lookup,
    custom_fields,
    edit_block,
    runtime,
    task_edits,
    unsorted,
    write_scope,
)
from src.services.core.crm.parallel import (
    followup as task_review,
)
from src.services.core.crm.parallel import journal as history
from src.services.core.crm.parallel.fields import lead_fields, seller_name
from src.services.core.crm.parallel.journal import public_operation
from src.services.core.crm.parallel.read_guard import ReadsBlocked
from src.services.core.crm.parallel.schema import EditRequest, baseline, revision
from src.services.core.crm.seller_field import SELLER_FIELD_ID

router = APIRouter(prefix="/api/crm/parallel", tags=["Parallel CRM"],
                   lifespan=runtime.lifespan)
router.include_router(parallel_calls.router)
router.include_router(parallel_tasks.router)
router.include_router(parallel_deliveries.router)
router.include_router(parallel_my_tasks.router)
router.include_router(parallel_chats.router)
router.include_router(parallel_unsorted.router)
router.include_router(parallel_contacts.router)
read_access = require_any_permission(Permission.LEAD_READ_ALL, Permission.LEAD_READ_ASSIGNED)
write_access = require_permissions(Permission.LEAD_WRITE)
outcome_access = require_permissions(Permission.LEAD_READ_ASSIGNED, Permission.LEAD_WRITE)
manage_access = require_permissions(Permission.USERS_MANAGE_LIMITED)
templates = Path(__file__).resolve().parent.parent / "templates"
HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}


def _scope(principal):
    enum = runtime.seller_scope(principal)
    return None if enum is None else (SELLER_FIELD_ID, enum)


def public_note(note):
    params = note.get("params") or {}
    item = {"id": note.get("id"), "created_at": note.get("created_at"),
            "type": note.get("note_type"), "text": params.get("text", "")}
    if note.get("note_type") in {"call_in", "call_out"}:
        duration = params.get("duration")
        item["call"] = {"direction": "in" if note["note_type"] == "call_in" else "out",
                        "duration": duration if isinstance(duration, int) else None}
    return item


CHECKS_LINK = '<a class="rail-item" href="/api/crm/parallel/checks">Tekshiruvlar</a>'
SIGNOUT_LINK = '<a class="rail-item" href="/api/auth/signout-everywhere">Chiqish</a>'
CHECKS_HEADING = ("<div><h1>Tekshiruvlar</h1><p>Rahbar uchun nazorat boʻlimlari. "
                  "Sotuvchilar bu sahifani koʻrmaydi.</p></div>")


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


@router.get("/assets/{asset}", dependencies=[read_access])
async def asset(asset: str, v: str | None = None):
    if asset not in {"parallel_crm.css", "parallel_callbacks.css", "parallel_callbacks.js",
                     "parallel_board.css", "parallel_board.js", "parallel_card.js", "parallel_calls.js", "parallel_drag.js",
                     "parallel_motion.css", "parallel_motion.js", "parallel_phone.css", "parallel_skin.css", "parallel_touch.js", "parallel_list.js",
                     "parallel_my_tasks.css", "parallel_my_tasks.js", "parallel_task_actions.js",
                     "parallel_chats.css", "parallel_chats.js", "parallel_contacts.js", "parallel_seller_chats.js",
                     "parallel_unsorted.css", "parallel_unsorted.js",
                     "parallel_journal.js", "parallel_tasks.js", "parallel_crm.js", "parallel_receipts.js", "parallel_followup.js", "parallel_sales.js"}:
        raise HTTPException(404)
    return Response((templates / asset).read_text(encoding="utf-8"),
                    media_type="text/css" if asset.endswith(".css") else "text/javascript",
                    headers={**HEADERS, **asset_cache(asset, v)})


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
        import logging
        logging.getLogger(__name__).warning("CRM assignment check failed: %s", type(exc).__name__)
        review["assignment_gaps"] = review["sales_assignment_gaps"] = review["meta_id_overlaps"] = None
    return review


class Search(BaseModel):
    q: str = Field(max_length=100)


def _search_text(request: Request, body: Search | None = None):
    """A search may be a client's phone number. URLs are written to access logs, bodies are not."""
    if request.query_params.get("q"):
        raise HTTPException(400, "Qidiruv yangilandi. Sahifani qayta oching.", headers=HEADERS)
    if request.method != "POST":
        return ""
    same_origin(request)
    return body.q.strip() if body else ""


@router.get("/snapshot")
@router.post("/snapshot")
async def snapshot(request: Request, principal: Principal = read_access, offset: int = Query(0, ge=0),
                   q: str = Depends(_search_text), sales_gaps: bool = False,
                   sales_access: bool = False, followup: task_review.Filter = "all",
                   journal_offset: int = Query(0, ge=0, le=2**63-1), tracked: UUID | None = None,
                   focus_id: int | None = Query(None, gt=0, le=2**63-1),
                   pipeline: int | None = Query(None, gt=0, le=2**63-1)):
    store = await runtime.get_store()
    scope = _scope(principal)
    manager = (scope is None and has_permission(principal, Permission.LEAD_READ_ALL)
               and has_permission(principal, Permission.USERS_MANAGE_LIMITED))
    if (sales_gaps or sales_access or followup != "all") and not manager:
        raise HTTPException(403, "Manager access required")
    active = await asyncio.to_thread(assignment_review.active_seller_enums) if manager else None
    limit = board_cards.BOARD_LIMIT if pipeline is not None and not (q or sales_gaps or sales_access) else 200
    if sales_access:
        leads, total, deadlines = await task_review.manager_page(store, active, q, followup, offset)
    elif followup != "all":
        raise HTTPException(400, "Assignment review required")
    else:
        # Bitta voronka, ochiq bitimlar. Qidiruv barcha voronka va yopilgan bitimlarda ishlaydi.
        board = pipeline is not None and not sales_gaps and not q
        leads, total = await store.entities(
            "leads", field_enum=scope, limit=limit, offset=offset, query=q, sales_gaps=sales_gaps,
            pipeline_id=pipeline if board else None, open_only=board,
        )
    pipelines, _ = await store.entities("pipelines", limit=1000)
    users, _ = await store.entities("users", limit=1000)
    from src.services.core.crm.parallel.reports import coverage_fresh
    kinds = ("leads",)
    metadata = await store.metadata(("sync", "account", *board_cards.CARD_META))
    sync = metadata.get("sync", {"state": "never_synced"})
    account = metadata.get("account")
    fresh = coverage_fresh(metadata, kinds)
    review = await _manager_review(store, active, leads_fresh=fresh) if manager else {}
    if sales_access:
        review["followup"] = deadlines
    return packed_json(request, {
        **review,
        "mode": "parallel", "enabled": runtime.enabled(), "writeback": runtime.writable(),
        "can_write": has_permission(principal, Permission.LEAD_WRITE),
        "can_manage": has_permission(principal, Permission.USERS_MANAGE_LIMITED),
        "can_view_sales_plan": manager and _sales_owner(principal),
        "can_review_tasks": manager and parallel_tasks.allowed(principal),
        "can_review_deliveries": manager and parallel_deliveries.allowed(principal),
        "sync": sync, "account": account,
        "source_url": (account or {}).get("source_url"),
        "leads_checked_at": metadata.get("checked_leads"),
        "leads_covered_until": metadata.get("cursor_leads"),
        "leads_fresh": fresh,
        "leads": [{**lead, "revision": revision(lead), "seller": seller_name(lead),
                   **({"assignment_status": assignment_review.assignment_status(lead, active)}
                      if manager else {})}
                  for lead in leads],
        "cards": await board_cards.card_details(store, leads, metadata),
        "unsorted": await parallel_unsorted.snapshot(
            store, principal, None if sales_gaps or sales_access else pipeline, q),
        "searching": bool(q), "loaded_total": total, "offset": offset, "limit": limit,
        "pipelines": pipelines, "users": [{"id": u["id"], "name": u.get("name")}
                                         for u in users],
        **await history.board(store, principal, write_scope.journal(principal, scope), leads,
                              offset=journal_offset, focus_id=focus_id, tracked=tracked),
        "seller_view": scope is not None,
    }, HEADERS)


def _sales_owner(principal):
    return principal.role is Role.OWNER and principal.auth_type in ("session", "trusted_proxy")


@router.get("/callbacks", response_class=HTMLResponse)
async def callback_review(
    principal: Principal = read_access,
    before: int | None = Query(None, ge=1, le=2**63-1),
    related: int | None = Query(None, ge=1, le=2**63-1),
):
    if not _sales_owner(principal) or _scope(principal) is not None:
        raise HTTPException(403, "Owner session required", headers=HEADERS)
    return await callback_inbox.owner_page(before, related)


@router.post("/callbacks/{receipt_id}/assignment")
async def assign_callback(receipt_id: int, body: callback_inbox.Change, request: Request, principal: Principal = write_access):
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


@router.get("/overlaps")
async def overlaps(principal: Principal = read_access):
    """Review only visible active deals. Never return phone numbers or contact IDs."""
    from src.api.crm import phone_check as crm_phone_check
    scope = _scope(principal)
    if scope is None and not has_permission(principal, Permission.LEAD_READ_ALL):
        raise HTTPException(403, "Missing lead scope")
    data = await crm_phone_check.overlaps(await runtime.get_store(), scope)
    if scope != _scope(principal):
        raise HTTPException(403, "CRM ruxsati oʻzgardi.", headers=HEADERS)
    if data is None:
        raise HTTPException(503, "CRM yangilanmoqda. Keyinroq qayta tekshiring.", headers=HEADERS)
    return JSONResponse(data, headers=HEADERS)


@router.post("/phone-check")
async def phone_check(body: NewLead, request: Request, principal: Principal = write_access,
                      reader: Principal = read_access):
    from src.api.crm.phone_check import preflight
    from src.services.core.crm.parallel.duplicates import digits
    same_origin(request)
    scope = _scope(reader)
    number = digits(normalize_lead_phone(body.phone))
    if not number:
        raise HTTPException(422, "Telefon raqamini tekshiring")
    store = await runtime.get_store()
    check = await preflight(store, scope, number, reader)
    if scope != _scope(reader):
        raise HTTPException(403, "CRM ruxsati oʻzgardi.", headers=HEADERS)
    return JSONResponse(check, headers=HEADERS)


@router.post("/leads", status_code=201)
async def intake(body: NewLead, request: Request, principal: Principal = write_access):
    same_origin(request)
    if not runtime.writable():
        raise HTTPException(409, "CRM read only")
    return await create_lead(body, principal)


@router.get("/leads/{lead_id}")
async def detail(lead_id: int, principal: Principal = read_access):
    store = await runtime.get_store()
    access = write_scope.journal(principal, _scope(principal))
    lead = await runtime.owned_lead(store, lead_id, principal)
    contacts = []
    for ref in lead.get("_embedded", {}).get("contacts", []):
        contact = await store.get("contacts", ref["id"])
        if contact:
            contacts.append(contact)
    companies = []
    for ref in lead.get("_embedded", {}).get("companies") or []:
        company = await store.get("companies", ref.get("id")) if isinstance(ref, dict) else None
        if company:
            companies.append({"id": company["id"], "name": company.get("name")})
    tasks = await store.tasks_for(lead_id)
    total = await store.task_count(lead_id)
    definitions = await store.meta("lead_fields")
    block = await edit_block.hidden(store, lead_id)
    active = await history.card(store, principal, access, lead)
    return JSONResponse({"active_operation": active, "edit_block": None if active else block,
                         "lead": {**lead, "revision": revision(lead)},
                         "fields": lead_fields(lead, definitions, manager=has_permission(
                             principal, Permission.USERS_MANAGE_LIMITED)),
                         "contacts": contacts,
                         "contact_deals": await contact_lookup.other_deals(store, lead), "companies": companies, "tasks": tasks,
                         "tasks_total": total}, headers=HEADERS)


@router.get("/leads/{lead_id}/notes")
async def notes(lead_id: int, principal: Principal = read_access):
    store = await runtime.get_store()
    await runtime.owned_lead(store, lead_id, principal)
    scope = runtime.seller_scope(principal)
    mirrored = await store.meta("checked_notes")
    remote = runtime.get_remote()
    try:
        if scope is not None or not mirrored:
            # A seller is re-checked against amoCRM: a lead reassigned since the
            # last pull must stop showing its history at once. Fails closed.
            current = await remote.lead(lead_id)
            if not runtime.visible_to(current, scope):
                raise HTTPException(404, "Bitim topilmadi")
        if mirrored:
            # The mirror holds every note and call since the first full pull.
            return JSONResponse({"notes": [public_note(n)
                                           for n in await store.notes_for(lead_id)],
                                 "scope": "mirror"}, headers=HEADERS)
        return JSONResponse({"notes": await remote.notes(lead_id),
                             "scope": "latest_50"}, headers=HEADERS)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(503, "Izohlarni amoCRM'dan olib bo'lmadi") from exc


@router.patch("/leads/{lead_id}", status_code=202)
async def edit(lead_id: int, body: EditRequest, request: Request,
               principal: Principal = write_access):
    same_origin(request)
    if not runtime.writable():
        raise HTTPException(409, "Tahrirlash hali yoqilmagan")
    store = await runtime.get_store()
    lead = await runtime.owned_lead(store, lead_id, principal)
    patch = body.patch.model_dump(exclude_unset=True)
    request_id = str(body.request_id)
    journal = write_scope.journal(principal, _scope(principal))
    existing = await store.operation(request_id, **journal)
    if existing:
        if (existing["actor"] != principal.subject or existing["lead_id"] != lead_id
                or json.loads(existing["base"]).get("actor_scope") != journal["actor_scope"]
                or json.loads(existing["patch"]) != patch):
            raise HTTPException(409, "Request ID conflict")
        return public_operation(existing)
    if revision(lead) != body.revision:
        raise HTTPException(409, "Bitim yangilangan. Qayta oching.")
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
    if any(key in patch for key in contact_edits.KEYS):
        base["contact"] = await contact_edits.prepare(
            store, runtime.get_remote(), lead, patch, journal["field_enum"])
    scope = _scope(principal)
    if scope != journal["field_enum"] or not runtime.visible_to(lead, scope[1] if scope else None):
        raise HTTPException(404, "Bitim topilmadi")
    try:
        operation = await store.enqueue(request_id, lead_id, principal.subject,
                                        base, patch, actor_scope=journal["actor_scope"])
    except ReadsBlocked:
        raise
    except Exception as exc:
        operation, refused = await edit_block.refusal(store, lead_id, request_id, patch, journal)
        if refused:
            raise HTTPException(*refused) from exc
    runtime.wake()
    return public_operation(operation)


@router.post("/operations/{operation_id}/discard")
async def discard(operation_id: str, request: Request,
                  principal: Principal = write_access):
    same_origin(request)
    store = await runtime.get_store()
    journal = write_scope.journal(principal, _scope(principal))
    operation = await store.operation(operation_id, **journal)
    if operation is None:
        raise HTTPException(404)
    # A request in the inbox has no mirrored lead yet. Its journal scope was checked above.
    if not unsorted.is_decision(operation):
        await runtime.owned_lead(store, operation["lead_id"], principal)
    if not await store.discard(operation_id, **journal):
        raise HTTPException(409, "Hozir bu o'zgarishni bekor qilib bo'lmaydi")
    return {"state": "discarded"}


@router.post("/sync", status_code=202)
async def sync(request: Request, principal: Principal = manage_access):
    same_origin(request)
    if not runtime.enabled():
        raise HTTPException(409, "Sinxronlash hali yoqilmagan")
    if runtime.read_status() == "blocked":
        await runtime.get_store()
    runtime.wake()
    return {"state": "requested"}
