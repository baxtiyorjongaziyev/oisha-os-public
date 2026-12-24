"""Read Instagram chat references for historical reconciliation without changing the CRM."""
from __future__ import annotations

import asyncio
import re
from collections import Counter, defaultdict
from dataclasses import replace
from itertools import count

from ..amocrm_mcp.client import AmoReadError, NoContent
from ..crm.amocrm_pipeline_config import SALES_PIPELINE_ID
from . import direct_sources as source

_UNSORTED = "/api/v4/leads/unsorted"
_TALKS = "/api/v4/talks"
_CONTACTS = "/api/v4/contacts"
_BATCH = 100
_ORIGIN = re.compile(
    r"(?:amo[._-])?(?:instagram|инстаграм)(?:[ ._-]+(?:business|direct|dm|messenger|messaging|chat|директ|бизнес))*",
    re.IGNORECASE,
)


def _positive(value):
    return type(value) is int and value > 0


def _identifier(value):
    if isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,18}", value):
        return int(value)
    return value if _positive(value) else None


def _instagram(value):
    return source.instagram(value) or (isinstance(value, str) and bool(source._IG_SERVICE.fullmatch(value)))


def _page(data, kind, page):
    if isinstance(data, NoContent) and page == 1:
        return [], False
    index = data.get("_page", page)
    rows = data["_embedded"][kind]
    total = data.get("_total_items")
    if "_links" not in data and type(total) is int and total >= 0 and isinstance(rows, list):
        # Talks report a total instead of links. Every page must hold exactly its share.
        if index != page or len(rows) != max(0, min(250, total - (page - 1) * 250)) or (not rows and page > 1):
            raise ValueError("Invalid page")
        return rows, page * 250 < total
    links = data.get("_links", {})
    if not _positive(index) or index != page or not isinstance(rows, list) or not isinstance(links, dict):
        raise ValueError("Invalid page")
    more = links.get("next")
    if more is not None:
        href = more.get("href") if isinstance(more, dict) else None
        if not isinstance(href, str) or not href.strip():
            raise ValueError("Invalid continuation")
    if not rows and (more or page > 1):
        raise ValueError("Missing page")
    if len(rows) > 250 or (len(rows) == 250 and "_links" not in data):
        raise ValueError("Unverified page boundary")
    return rows, more is not None


async def _read(crm, path, filters):
    """Discard an incomplete source. Never follow a server-supplied URL or widen the MCP allowlist."""
    if path == _TALKS:
        return await _read_talks(crm, Counter(), filters)
    kind = path.rsplit("/", 1)[-1]
    field = {_UNSORTED: "uid", _CONTACTS: "id"}[path]
    seen = set()
    records = []
    for page in count(1):
        params = dict(filters, page=page, limit=250)
        data = await crm.get(path, params)
        rows, more = _page(data, kind, page)
        for row in rows:
            key = row[field]
            valid = isinstance(key, str) and key.strip() if field == "uid" else _positive(key)
            if not valid or key in seen:
                raise ValueError("Missing or repeated record key")
            seen.add(key)
            records.append(row)
        if not more:
            return records


async def _fetch_talks(crm, page, counts, filters):
    """Only retry the same private, idempotent GET. The client already honors rate limits."""
    for attempt in range(3):
        try:
            return await crm._send(crm._get, _TALKS, params=dict(filters, page=page, limit=250), idempotent=True)
        except (AmoReadError, OSError, ValueError) as exc:
            permanent = ("unauthorized", "auth temporarily blocked", "not found", "rejected", "HTTP 4")
            if attempt == 2 or any(reason in str(exc) for reason in permanent):
                raise
            counts["talks_retries"] += 1
            await asyncio.sleep(0.5 * 2 ** attempt)


def _overlap(rows, seen, previous, counts):
    """Allow a shifted page boundary only when the prefix exactly repeats the prior suffix."""
    ids = [_identifier(row.get("talk_id")) if isinstance(row, dict) else None for row in rows]
    if not all(map(_positive, ids)):
        counts["talks_fail_key"] += 1
        raise ValueError("Invalid talk ID")
    if any(key in seen and seen[key] != row for key, row in zip(ids, rows)):
        counts["talks_fail_conflict"] += 1
        raise ValueError("Talk changed during pagination")
    overlap = sum(key in seen for key in ids)
    if (len(set(ids)) != len(ids) or
            (overlap and (overlap == len(ids) or ids[:overlap] != previous[-overlap:]))):
        counts["talks_fail_repeat"] += 1
        raise ValueError("Talk page failed to advance")
    counts["talks_overlap"] += overlap
    seen.update(zip(ids, rows))
    return ids


async def _read_talks(crm, counts, filters=None):
    seen, previous = {}, []
    for page in count(1):
        try:
            data = await _fetch_talks(crm, page, counts, filters or {})
        except Exception:
            counts["talks_fail_read"] += 1
            raise
        counts["talks_pages"] += 1
        if isinstance(data, NoContent):
            counts["talks_end_204"] += 1
            break
        try:
            raw = data["_embedded"]["talks"]
            if isinstance(raw, list):
                counts["talks_raw"] += len(raw)
                counts["talks_ig_raw"] += sum(
                    _instagram(row.get("origin")) for row in raw if isinstance(row, dict)
                )
            rows, more = _page(data, "talks", page)
        except Exception:
            counts["talks_fail_page"] += 1
            raise
        previous = _overlap(rows, seen, previous, counts)
        if not more:
            break
    return list(seen.values())


def _reference(row, key, kind):
    """Honor either representation. Reject disagreement or non-unique links."""
    ref = _identifier(row.get(key))
    if row.get(key) is not None and ref is None:
        return None
    refs = (row.get("_embedded") or {}).get(kind)
    if refs is not None:
        linked = source._history_id(row, kind)
        if not isinstance(refs, list) or not linked or (ref is not None and linked != ref):
            return None
        if ref is None:
            ref = linked
    return ref if _positive(ref) else None


def _talk(row):
    origin = row.get("origin")
    if not _instagram(origin) or not (_ORIGIN.fullmatch(origin.strip()) or source._IG_SERVICE.fullmatch(origin)):
        return None
    if row.get("entity_type") != "lead" or row.get("is_deleted"):
        return None
    lead = _reference(row, "entity_id", "leads")
    contact = _reference(row, "contact_id", "contacts")
    chat = row.get("chat_id")
    if not lead or not contact or not isinstance(chat, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", chat):
        return None
    created = row.get("created_at")
    # Talk summaries have no proven inbound text, even if a provider includes a preview.
    return source.Chat("", lead, contact, created if _positive(created) else 0, chat, "", "", "")


def _incoming(row):
    item = source.parse(row, historical=True)
    if not item:
        return None
    meta = row.get("metadata") or {}
    client = meta.get("client") or {}
    senders = (client.get("igsid"), meta.get("igsid"), client.get("instagram_scoped_id"))
    if any(str(value) != item.sender for value in senders if value is not None and value != ""):
        return None
    # The chat category documents last_message_text as the last message from the customer.
    # Do not use it if a provider identifies an outbound or ambiguous direction.
    for key in ("last_message_direction", "direction"):
        if key in meta and meta[key] not in ("in", "incoming", "inbound"):
            return replace(item, text="")
    return item


def _exclude(row, excluded):
    """Keep both sides of contradictory references out of subsequent identity lookups."""
    if cid := _identifier(row.get("contact_id")):
        excluded.add(("contacts", cid))
    if row.get("entity_type") == "lead" and (lid := _identifier(row.get("entity_id"))):
        excluded.add(("leads", lid))
    links = row.get("_embedded") or {}
    for kind in ("leads", "contacts"):
        for ref in links.get(kind) or []:
            if isinstance(ref, dict) and (value := _identifier(ref.get("id"))):
                excluded.add((kind, value))


def _parse(rows, kind, counts, excluded):
    accepted = []
    for row in rows:
        if kind == "unsorted":
            if row.get("category") != "chats" or row.get("pipeline_id") != SALES_PIPELINE_ID:
                continue
            meta = row.get("metadata") or {}
            origins = (row.get("source_name"), meta.get("source_name"), meta.get("service"), meta.get("origin"))
        else:
            origins = (row.get("origin"),)
        if not any(map(_instagram, origins)):
            continue
        counts[kind + "_ig_origin"] += 1
        if kind == "unsorted":
            source.audit_shape(row, counts)
        try:
            item = _incoming(row) if kind == "unsorted" else _talk(row)
        except (AttributeError, KeyError, TypeError, ValueError):
            _exclude(row, excluded)
            raise
        if item is None:
            _exclude(row, excluded)
        else:
            accepted.append(item)
    return accepted


def _unique(chats, excluded, counts):
    """One destination per identity. Multiple sessions on the same chat share one destination."""
    groups = defaultdict(list)
    routes = defaultdict(set)
    for item in chats:
        target = (item.lead, item.contact)
        groups[target].append(item)
        for field in ("lead", "contact", "chat", "sender", "username"):
            value = getattr(item, field)
            if value:
                routes[field, value].add(target)
    blocked = {key for values in routes.values() if len(values) > 1 for key in values}
    for key, items in groups.items():
        chat_ids = {item.chat for item in items if item.chat}
        unsorted = [item for item in items if item.uid]
        if (key in blocked or ("leads", key[0]) in excluded or ("contacts", key[1]) in excluded
                or len(chat_ids) > 1 or len(unsorted) > 1):
            excluded.update({("leads", key[0]), ("contacts", key[1])})
            counts["crm_conflicts"] += 1
            continue
        selected = unsorted[0] if unsorted else min(items, key=lambda item: item.created)
        yield replace(selected, chat=next(iter(chat_ids), ""))


def contact_handle(contact, *, strict=False):
    """Accept one consistent structured account, including dedicated custom text fields."""
    names = set()
    for field in contact.get("custom_fields_values") or []:
        dedicated = (field.get("field_name") in ("Instagram", "Инстаграм")
                     and field.get("field_code") in (None, "")
                     and field.get("field_type") in (None, "text", "url"))
        for item in field.get("values") or []:
            if dedicated:
                raw = item.get("value")
                if raw is None or raw == "":
                    continue
                name = source.handle(raw, explicit=True) if isinstance(raw, str) else ""
                if not name or name.isdigit() or name in {"p", "stories", "reel", "reels", "direct", "explore"}:
                    if strict:
                        raise ValueError("Unverified Instagram handle")
                    return ""
            else:
                # Resolve each value separately so a conflicting standard field cannot look empty.
                one = {"field_code": field.get("field_code"), "values": [item]}
                name = source.contact_handle({"custom_fields_values": [one]})
            if name:
                names.add(name)
    if strict and len(names) > 1:
        raise ValueError("Conflicting Instagram handles")
    return names.pop() if len(names) == 1 else ""


async def _contacts(crm, chats, counts, excluded):
    """Resolve missing handles in bounded batches. Never infer from a display name."""
    identified = {row.contact for row in chats if row.username or row.sender}
    ids = sorted({row.contact for row in chats} - identified)
    handles = {}
    for start in range(0, len(ids), _BATCH):
        batch = ids[start:start + _BATCH]
        try:
            contacts = await _read(crm, _CONTACTS, {"filter[id][]": batch})
            if any(contact["id"] not in batch for contact in contacts):
                raise ValueError("Unexpected contact")
            names = {}
            for contact in contacts:
                cid = contact["id"]
                if contact.get("is_deleted"):
                    excluded.add(("contacts", cid))
                    continue
                try:
                    names[cid] = contact_handle(contact, strict=True)
                except ValueError:
                    excluded.add(("contacts", cid))
        except Exception:  # noqa: BLE001 - an inaccessible batch must not erase independent identities
            counts["contact_error"] += 1
            continue
        counts["contact_unavailable"] += len(batch) - len(names)
        handles.update(names)
    return [replace(item, username=handles.get(item.contact, item.username)) for item in chats]


async def collect(crm, counts: Counter, excluded=None) -> list[source.Chat]:
    """Gather sales unsorted rows and historical IG talks. Recheck live lead ownership before use."""
    for key in ("unsorted_chats", "ig_talks", "unsorted_scanned", "talks_scanned", "crm_with_handle",
                "crm_with_igsid", "unsorted_ig_origin", "talks_ig_origin",
                "unsorted_error", "talks_error", "contact_error", "talks_pages",
                "talks_raw", "talks_ig_raw", "talks_retries", "talks_overlap", "talks_end_204"):
        counts[key] += 0
    chats = []
    if excluded is None:
        excluded = set()
    try:
        rows = await _read(crm, _UNSORTED, {"filter[category][]": "chats", "filter[pipeline_id]": SALES_PIPELINE_ID})
        counts["unsorted_scanned"] += len(rows)
        inbox = _parse(rows, "unsorted", counts, excluded)
        counts["unsorted_chats"] += len(inbox)
        chats.extend(inbox)
    except Exception:  # noqa: BLE001 - preserve independent talks on source failure
        counts["unsorted_error"] += 1
    try:
        rows = await _read_talks(crm, counts)
        counts["talks_scanned"] += len(rows)
        try:
            talks = _parse(rows, "talks", counts, excluded)
        except Exception:
            counts["talks_fail_parse"] += 1
            raise
        counts["ig_talks"] += len(talks)
        chats.extend(talks)
    except Exception:  # noqa: BLE001 - preserve independent inbox on source failure
        counts["talks_error"] += 1
    result = list(_unique(await _contacts(crm, chats, counts, excluded), excluded, counts))
    counts["crm_with_handle"] += sum(bool(item.username) for item in result)
    counts["crm_with_igsid"] += sum(bool(item.sender) for item in result)
    return result
