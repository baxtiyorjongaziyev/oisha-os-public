"""Strict, request-scoped phone resolution for automated CRM writes."""
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps

import requests


class PhoneLookupError(RuntimeError):
    reason = "phone_check_failed"


class AmbiguousPhone(PhoneLookupError):
    reason = "ambiguous_phone"


# asyncio.to_thread copies the context. Each submission owns its evidence.
_scope = ContextVar("phone_write_checks", default=None)
_LIMIT = 250


@contextmanager
def checked_writes():
    token = _scope.set({})
    try:
        yield
    finally:
        _scope.reset(token)


def checking():
    return _scope.get() is not None


def guard_write(method):
    """Standalone callers expect None. Hunter needs the specific hold reason."""
    @wraps(method)
    async def guarded(*args, **kwargs):
        if checking():
            return await method(*args, **kwargs)
        with checked_writes():
            try:
                return await method(*args, **kwargs)
            except PhoneLookupError:
                return None
    return guarded


def _id(value):
    if type(value) is not int or value <= 0:
        raise PhoneLookupError
    return value


def _links(row, kind):
    links = row["_embedded"][kind]
    if not isinstance(links, list):
        raise PhoneLookupError
    return frozenset(_id(ref["id"]) for ref in links)


def _pages(client, kind, **params):
    url = f"{client.base_url}/api/v4/{kind}"
    for page in range(1, 6):
        response = requests.get(url, headers=client._get_headers(), timeout=30,
                                params=dict(params, limit=_LIMIT, page=page))
        if response.status_code == 204 and page == 1:
            return
        if response.status_code != 200:
            raise PhoneLookupError
        data = response.json()
        rows = data["_embedded"][kind]
        more = data.get("_links", {}).get("next")
        if not isinstance(rows, list) or (not rows and (more or page > 1)):
            raise PhoneLookupError
        if more is not None and (not isinstance(more, dict) or (more and not more.get("href"))):
            raise PhoneLookupError
        for row in rows:
            _id(row["id"])
            if row.get("is_deleted"):
                raise PhoneLookupError
            yield row
        if not more:
            return
    raise PhoneLookupError


def _matches(row, number):
    from ..parallel.duplicates import digits

    phones = set()
    for field in row["custom_fields_values"]:
        if field.get("field_code") == "PHONE":
            for item in field["values"]:
                phones.add(digits(item["value"]))
    if not phones or "" in phones:
        raise PhoneLookupError
    return number in phones


def _search(client, number):
    queries = [number]
    if number.startswith("998") and len(number) == 12:
        queries.append(number[-9:])
    found = None
    for query in queries:
        for row in _pages(client, "contacts", query=query, **{"with": "leads"}):
            if not _matches(row, number):
                continue
            if found and found["id"] != row["id"]:
                raise AmbiguousPhone
            links = _links(row, "leads")
            if found and _links(found, "leads") != links:
                raise PhoneLookupError
            found = row
    return found


def exact_contact(client, phone):
    from ..parallel.duplicates import digits

    try:
        number = digits(phone)
        if not number:
            raise PhoneLookupError
        client._load_token()
        row = _search(client, number)
        evidence = _scope.get()
        identity = (row["id"], _links(row, "leads")) if row else None
        if evidence is not None and evidence.setdefault(number, identity) != identity:
            raise PhoneLookupError
        return row
    except PhoneLookupError:
        raise
    except Exception as exc:
        raise PhoneLookupError from exc


def _eligible(client, row, pipeline_id):
    ids = _links(row, "leads")
    if not ids:
        return None
    if len(ids) > _LIMIT:
        raise PhoneLookupError
    seen, active = set(), []
    for lead in _pages(client, "leads", **{"filter[id][]": sorted(ids), "with": "contacts"}):
        lid = lead["id"]
        if lid not in ids or lid in seen or row["id"] not in _links(lead, "contacts"):
            raise PhoneLookupError
        seen.add(lid)
        pipeline = _id(lead["pipeline_id"])
        if _id(lead["status_id"]) not in (142, 143) and pipeline_id in (None, pipeline):
            active.append(lead)
    if seen != ids:
        raise PhoneLookupError
    if len(active) > 1:
        raise AmbiguousPhone
    return active[0] if active else None


def active_lead(client, phone, pipeline_id):
    from ..parallel.duplicates import digits

    try:
        row = exact_contact(client, phone)
        active = _eligible(client, row, pipeline_id) if row else None
        evidence = _scope.get()
        key = (digits(phone), pipeline_id)
        target = active["id"] if active else None
        if evidence is not None and evidence.setdefault(key, target) != target:
            raise PhoneLookupError
        return active
    except PhoneLookupError:
        raise
    except Exception as exc:
        raise PhoneLookupError from exc


def verify_known(known, active, phone, sender_confirmed):
    """A stale local binding must never override a finished live lookup."""
    if active and active.get("id") != known:
        raise AmbiguousPhone
    if not active:
        from ..parallel.duplicates import digits

        number = digits(phone)
        evidence = _scope.get() or {}
        if number in evidence and (evidence[number] is not None or not sender_confirmed):
            raise AmbiguousPhone
