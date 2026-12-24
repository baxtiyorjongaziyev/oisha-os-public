"""Persist the accepted lead before any remote contact or deal creation."""
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import json
import logging
import time

from . import intake_links, manual as manual_receipt, runtime
from .manual import ManualIntakeUnverified
from .read_guard import ReadsBlocked
from .remote import AmoRemote


# asyncio.to_thread copies context, so the synchronous phone writer can
# report a definite rejection to its caller without sharing unrelated requests.
_outcome = ContextVar("lead_outcome", default=None)


@contextmanager
def observe_rejection():
    """Share definite HTTP rejection evidence with locally journalled CRM writes."""
    outcome = {}
    token = _outcome.set(outcome)
    try:
        yield outcome
    finally:
        _outcome.reset(token)


def mark_lookup_failed():
    """Only the pre-write contact lookup may signal that no POST has run."""
    outcome = _outcome.get()
    if outcome is not None:
        outcome["rejected"] = True
        return True
    return False


def lookup_failed():
    if mark_lookup_failed():
        raise ContactLookupUnavailable("Contact lookup failed before publication")


class ContactLookupUnavailable(RuntimeError):
    pass


def separate_contact_created(contact_id):
    # If the subsequent deal is rejected, a retry would create a second contact.
    outcome = _outcome.get()
    if outcome is not None:
        outcome["contact_created"] = contact_id


def rejected(status, *, note=False):
    outcome = _outcome.get()
    if outcome is not None and status in (400, 401, 403, 404, 422, 429):
        outcome["note_rejected" if note else "rejected"] = True


def _identify(payload):
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode()).hexdigest(), raw


async def unresolved(payload):
    """Read the exact publish reservation without claiming it or issuing a remote request."""
    if not runtime.writable():
        return False
    store = await runtime.get_store()
    fingerprint, _ = _identify(payload)
    rows = await store.sql(
        """SELECT 1 FROM parallel_crm_intake WHERE fingerprint=?
           AND state='uncertain' AND remote_id IS NULL""", [fingerprint],
    )
    return bool(rows)


async def reserve(store, payload):
    fingerprint, raw = _identify(payload)
    return await intake_links.claim(store, fingerprint, raw, int(time.time()))


class ManualIntakeReplay(RuntimeError):
    """Do not expose an earlier deal or publish a second operator note."""


async def _accept_manual(client, payload, create, store=None, key=None):
    outcome = {}
    token = _outcome.set(outcome)
    remote_id = None
    confirmed = False
    try:
        candidate = await create()
        if candidate is None:
            return None
        if type(candidate) is not int or candidate <= 0:
            raise ManualIntakeUnverified
        remote_id = candidate
        contact_id = outcome.get("contact_created")
        actual = await AmoRemote(client).lead(remote_id)
        manual_receipt.verify(actual, remote_id, contact_id, payload)
        if store is not None:
            await manual_receipt.confirm(store, key, actual, contact_id, payload)
        confirmed = True
        return remote_id
    except Exception as exc:
        logging.getLogger(__name__).warning("Manual lead unconfirmed: %s", type(exc).__name__)
        raise ManualIntakeUnverified from exc
    finally:
        _outcome.reset(token)
        if store is not None:
            if not confirmed:
                rejected_before_contact = outcome.get("rejected") and not outcome.get("contact_created")
                state = "rejected" if remote_id is None and rejected_before_contact else "uncertain"
                try:
                    await store.sql(
                        """UPDATE parallel_crm_intake SET state=?,remote_id=?
                           WHERE fingerprint=? AND state='sending'""", [state, remote_id, key],
                    )
                except Exception as exc:
                    # Keep the original sending reservation in place on storage failure.
                    raise ManualIntakeUnverified from exc
            runtime.wake()


async def accept(client, payload, create, *, manual=False, allow_replay=True):
    if not runtime.writable():
        if manual:
            return await _accept_manual(client, payload, create)
        return await create()
    store = await runtime.get_store() if manual else await runtime.get_store(for_receipt=True)
    key, existing = await reserve(store, payload)
    if not key:
        if manual:
            raise ManualIntakeReplay
        return existing if allow_replay else None
    if manual:
        return await _accept_manual(client, payload, create, store, key)
    remote_id = None
    state = "uncertain"
    outcome = {}
    token = _outcome.set(outcome)
    try:
        remote_id = await create()
        if remote_id:
            actual = await AmoRemote(client).lead(remote_id)
            if actual["id"] != remote_id:
                raise ValueError("Lead identity mismatch")
            await store.upsert("leads", actual, int(time.time()))
            state = "verified"
    except Exception as exc:
        logging.getLogger(__name__).warning("Lead intake requires review: %s", type(exc).__name__)
        if not remote_id:
            raise
    finally:
        _outcome.reset(token)
        if not remote_id and outcome.get("rejected") and not outcome.get("contact_created"):
            state = "rejected"
            parent = _outcome.get()
            if parent is not None:
                parent["rejected"] = True
        await store.sql(
            """UPDATE parallel_crm_intake SET state=?,remote_id=?,
               payload=CASE WHEN ?='verified' THEN '{}' ELSE payload END
               WHERE fingerprint=? AND state='sending'""", [state, remote_id, state, key])
        runtime.wake()
    return remote_id


async def review_counts(store):
    """Read-only journal exceptions, excluding known tombstones."""
    issues, links, _ = await intake_links.audit(store)
    return intake_links.exceptions(issues, links)


async def _hunter_store(store):
    """Read delivery history from its writer's database, with separate backoff."""
    from .storage import SQLiteMirror
    from .store import Store

    if not isinstance(getattr(store, "pool", None), SQLiteMirror):
        return store
    if store.pool.hunter is None:
        from src.database_pool import db_pool

        store.pool.hunter = Store(db_pool, source="Hunter")
    source = store.pool.hunter
    await source.reads.check(source.sql)
    return source


async def meta_delivery_review(store):
    """Group unresolved events without exposing form or customer data."""
    from . import meta_review

    try:
        return meta_review.summary(*await meta_review.collect(store))
    except ReadsBlocked:
        return None
    except Exception as exc:
        logging.getLogger(__name__).warning("Meta delivery review failed: %s", type(exc).__name__)
        return None


async def meta_receipts(store):
    from . import meta_review

    return await meta_review.compare(store)
