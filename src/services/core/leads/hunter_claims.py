"""Serialize Hunter identities with single-statement SQLite writes, without holding
a database transaction during network calls. Only preflight leases may expire.
"""
from __future__ import annotations

import json
import time
from uuid import uuid4


KEY_SCHEMA = """CREATE TABLE IF NOT EXISTS hunter_keys (
    key TEXT PRIMARY KEY,
    lead_id INTEGER,
    reserved_at INTEGER,
    updated_at INTEGER NOT NULL,
    claim_owner TEXT)"""


class LeaseLost(Exception):
    """Another worker reclaimed at least one identity before the write."""


class UnconfirmedWrite(Exception):
    """A remote mutation may have happened. Do not repeat automatically."""


async def ensure_schema(sql):
    probe = "SELECT name FROM pragma_table_info('hunter_keys') WHERE name='claim_owner'"
    if not await sql(probe):
        try:
            await sql("ALTER TABLE hunter_keys ADD COLUMN claim_owner TEXT")
        except Exception:
            # A concurrent initializer may have just finished the migration.
            if not await sql(probe):
                raise


class Claim:
    def __init__(self, sql, keys, stamp):
        self.sql = sql
        self.keys = list(dict.fromkeys(keys))
        self.payload = json.dumps(self.keys)
        self.owner = uuid4().hex + stamp
        self.post = f"post:{self.owner}"
        self.posting = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        # Cancellation can interrupt a thread-backed POST or the local journal.
        # Keep uncertain writes held until their remote outcome is reconciled.
        if exc_type is None or not self.posting:
            await self.release()

    async def release(self):
        await self.sql(
            """UPDATE hunter_keys SET claim_owner=NULL, reserved_at=NULL
               WHERE key IN (SELECT value FROM json_each(?)) AND claim_owner IN (?,?)""",
            [self.payload, self.owner, self.post],
        )

    async def arm(self):
        rows = await self.sql(
            """UPDATE hunter_keys SET claim_owner=?, reserved_at=?
               WHERE key IN (SELECT value FROM json_each(?))
                 AND (SELECT count(*) FROM hunter_keys
                      WHERE key IN (SELECT value FROM json_each(?))
                        AND claim_owner IN (?,?))=?
               RETURNING key""",
            [self.post, int(time.time()), self.payload, self.payload,
             self.owner, self.post, len(self.keys)],
        )
        if not self.complete(rows):
            raise LeaseLost
        self.posting = True

    async def bind(self, lead_id):
        rows = await self.sql(
            """UPDATE hunter_keys SET lead_id=?, updated_at=?
               WHERE key IN (SELECT value FROM json_each(?))
                 AND (SELECT count(*) FROM hunter_keys
                      WHERE key IN (SELECT value FROM json_each(?)) AND claim_owner=?)=?
               RETURNING key""",
            [lead_id, int(time.time()), self.payload, self.payload, self.post, len(self.keys)],
        )
        if not self.complete(rows):
            raise UnconfirmedWrite

    def complete(self, rows):
        return sorted(r["key"] for r in rows) == sorted(self.keys)


async def checked_remote(operation, *, note=False):
    """The legacy client also returns False / None after an ambiguous HTTP failure."""
    from ..crm.amocrm.phone_lookup import PhoneLookupError
    from ..crm.parallel.intake import observe_rejection

    try:
        with observe_rejection() as outcome:
            result = await operation
    except PhoneLookupError:
        if not note:
            raise
        raise UnconfirmedWrite from None
    except Exception as exc:
        raise UnconfirmedWrite from exc
    if not result:
        rejected = outcome.get("note_rejected" if note else "rejected")
        if not rejected or outcome.get("contact_created"):
            raise UnconfirmedWrite
    return result


async def link(sql, keys, lead_id, ttl):
    held = await reserve(sql, keys, ttl)
    if not held:
        raise LeaseLost
    async with held:
        await held.arm()
        await held.bind(lead_id)


async def reserve(sql, keys, ttl, stamp=""):
    if not keys:
        return None
    claim = Claim(sql, keys, stamp)
    now = int(time.time())
    rows = await sql(
        """INSERT INTO hunter_keys(key,lead_id,reserved_at,updated_at,claim_owner)
           SELECT value,NULL,?,?,? FROM json_each(?)
           WHERE NOT EXISTS (
               SELECT 1 FROM hunter_keys
               WHERE key IN (SELECT value FROM json_each(?))
                 AND claim_owner IS NOT ?
                 AND (claim_owner GLOB 'post:*' OR reserved_at>=?
                      OR (reserved_at IS NULL AND claim_owner IS NOT NULL))
           )
           ON CONFLICT(key) DO UPDATE SET reserved_at=excluded.reserved_at,
                                          claim_owner=excluded.claim_owner
           RETURNING key""",
        [now, now, claim.owner, claim.payload, claim.payload, claim.owner, now - ttl],
    )
    if claim.complete(rows):
        return claim
    if rows:
        await claim.release()
    stale = await sql(
        """SELECT 1 AS held FROM hunter_keys WHERE key IN (SELECT value FROM json_each(?))
           AND claim_owner GLOB 'post:*' AND reserved_at<? LIMIT 1""",
        [claim.payload, now - ttl],
    )
    if stale:
        raise UnconfirmedWrite
    return None
