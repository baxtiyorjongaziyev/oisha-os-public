"""Durable mirror, checkpoints, edit journal and cross-process sync lease."""
from __future__ import annotations

import json
import time

from . import search
from .lead_identity import LIVE_ENTITY, LIVE_ROW
from .lead_search import matching_leads
from .read_guard import ReadGuard


# Limit the JSON parameter by UTF-8 bytes as well as row count. A single
# oversized record still gets its own statement, never a truncated payload.
_BATCH_BYTES = 384 * 1024


def _entity_batches(items, chunk):
    if chunk < 1:
        raise ValueError("invalid_chunk_size")
    batch = []
    size = 2
    for item in items:
        encoded = json.dumps(item, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        width = len(encoded.encode("utf-8"))
        if batch and (len(batch) >= chunk or size + width + 1 > _BATCH_BYTES):
            yield "[" + ",".join(batch) + "]"
            batch = []
            size = 2
        size += width + bool(batch)
        batch.append(encoded)
    if batch:
        yield "[" + ",".join(batch) + "]"


class Store:
    def __init__(self, pool, *, source="CRM"):
        self.pool = pool
        self.reads = ReadGuard(source)

    async def sql(self, query, params=None):
        try:
            rows = await self.pool.execute(query, params or [])
            await self.pool.commit()
            return rows
        except Exception as exc:
            self.reads.observe_error(exc)
            raise

    async def init(self):
        from .chat_replies import SCHEMA as reply_schema
        from .phone_guard import SCHEMA as phone_schema

        statements = [
            """CREATE TABLE IF NOT EXISTS parallel_crm_intake (
                fingerprint TEXT PRIMARY KEY, payload TEXT NOT NULL,
                state TEXT NOT NULL, remote_id INTEGER, created_at INTEGER NOT NULL)""",
            """CREATE TABLE IF NOT EXISTS parallel_crm_entities (
                kind TEXT NOT NULL, id INTEGER NOT NULL, owner_id INTEGER,
                payload TEXT NOT NULL, observed_at INTEGER NOT NULL,
                PRIMARY KEY(kind,id))""",
            """CREATE INDEX IF NOT EXISTS parallel_crm_entity_ref
                ON parallel_crm_entities(kind, json_extract(payload,'$.entity_id'))""",
            """CREATE TABLE IF NOT EXISTS parallel_crm_meta (
                key TEXT PRIMARY KEY, value TEXT NOT NULL)""",
            """CREATE TABLE IF NOT EXISTS parallel_crm_outbox (
                id TEXT PRIMARY KEY, lead_id INTEGER NOT NULL, actor TEXT NOT NULL,
                base TEXT NOT NULL, patch TEXT NOT NULL, state TEXT NOT NULL,
                reason TEXT, created_at INTEGER NOT NULL, changed_at INTEGER NOT NULL)""",
            """CREATE UNIQUE INDEX IF NOT EXISTS parallel_crm_one_edit
                ON parallel_crm_outbox(lead_id)
                WHERE state IN ('queued','sending','uncertain','conflict')""",
            """CREATE TABLE IF NOT EXISTS parallel_crm_audit (
                seq INTEGER PRIMARY KEY AUTOINCREMENT, operation_id TEXT NOT NULL,
                actor TEXT NOT NULL, state TEXT NOT NULL, reason TEXT,
                changed_at INTEGER NOT NULL)""",
            """CREATE TRIGGER IF NOT EXISTS parallel_crm_insert_audit
                AFTER INSERT ON parallel_crm_outbox BEGIN
                INSERT INTO parallel_crm_audit
                (operation_id,actor,state,reason,changed_at)
                VALUES(NEW.id,NEW.actor,NEW.state,NEW.reason,NEW.changed_at); END""",
            """CREATE TRIGGER IF NOT EXISTS parallel_crm_update_audit
                AFTER UPDATE ON parallel_crm_outbox BEGIN
                INSERT INTO parallel_crm_audit
                (operation_id,actor,state,reason,changed_at)
                VALUES(NEW.id,NEW.actor,NEW.state,NEW.reason,NEW.changed_at); END""",
            """CREATE TABLE IF NOT EXISTS parallel_crm_lease (
                id INTEGER PRIMARY KEY, token TEXT NOT NULL, expires INTEGER NOT NULL)""",
            *phone_schema, reply_schema,
        ]
        for statement in statements:
            await self.sql(statement)

    async def meta(self, key, default=None):
        rows = await self.sql("SELECT value FROM parallel_crm_meta WHERE key=?", [key])
        return json.loads(rows[0]["value"]) if rows else default

    async def metadata(self, keys):
        """Read related checkpoints in one statement, without caching across pulls."""
        rows = await self.sql(
            """SELECT key, value FROM parallel_crm_meta
               WHERE key IN (SELECT value FROM json_each(?))""",
            [json.dumps(list(keys))],
        )
        return {row["key"]: json.loads(row["value"]) for row in rows}

    async def set_meta(self, key, value):
        await self.sql(
            """INSERT INTO parallel_crm_meta(key,value) VALUES(?,?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value""",
            [key, json.dumps(value, ensure_ascii=False)],
        )

    async def set_metadata(self, updates, *, lease_token=None):
        """Publish related keys atomically, optionally fenced by the active worker."""
        encoded = {key: json.dumps(value, ensure_ascii=False) for key, value in updates.items()}
        rows = await self.sql(
            """INSERT INTO parallel_crm_meta(key,value)
               SELECT key,value FROM json_each(?) WHERE ? IS NULL OR EXISTS (
                   SELECT 1 FROM parallel_crm_lease WHERE id=1 AND token=? AND expires>=?
               )
               ON CONFLICT(key) DO UPDATE SET value=excluded.value RETURNING key""",
            [json.dumps(encoded, ensure_ascii=False), lease_token, lease_token, int(time.time())],
        )
        return bool(rows)

    async def upsert(self, kind, item, now):
        await self.sql(
            """INSERT INTO parallel_crm_entities
            (kind,id,owner_id,payload,observed_at) VALUES(?,?,?,?,?)
            ON CONFLICT(kind,id) DO UPDATE SET owner_id=excluded.owner_id,
            payload=excluded.payload,observed_at=excluded.observed_at""",
            [kind, item["id"], item.get("responsible_user_id"),
             json.dumps(item, ensure_ascii=False), now],
        )

    async def upsert_for_operation(self, kind, item, now, op_id, expected, *, lead_id=None):
        """Ignore a delayed read after the operation was recovered or discarded."""
        return bool(await self.sql(
            """INSERT INTO parallel_crm_entities (kind,id,owner_id,payload,observed_at)
               SELECT ?,?,?,?,? WHERE EXISTS (
                   SELECT 1 FROM parallel_crm_outbox WHERE id=? AND state=? AND lead_id=?
               )
               ON CONFLICT(kind,id) DO UPDATE SET owner_id=excluded.owner_id,
               payload=excluded.payload,observed_at=excluded.observed_at RETURNING id""",
            [kind, item["id"], item.get("responsible_user_id"), json.dumps(item, ensure_ascii=False),
             now, op_id, expected, lead_id or (item["id"] if kind == "leads" else item["entity_id"])],
        ))

    async def upsert_many(self, kind, items, now, chunk=250, *, lease_token=None):
        """Bind one JSON array per batch to avoid per-row parameter limits on Turso."""
        latest = {item["id"]: item for item in items}
        for batch in _entity_batches(latest.values(), chunk):
            await self.sql(
                """INSERT INTO parallel_crm_entities (kind,id,owner_id,payload,observed_at)
                   SELECT ?,json_extract(value,'$.id'),json_extract(value,'$.responsible_user_id'),
                          value,? FROM json_each(?) WHERE ? IS NULL OR EXISTS (
                       SELECT 1 FROM parallel_crm_lease WHERE id=1 AND token=? AND expires>=?
                   )
                   ON CONFLICT(kind,id) DO UPDATE SET owner_id=excluded.owner_id,
                   payload=excluded.payload,observed_at=excluded.observed_at""",
                [kind, now, batch, lease_token, lease_token, int(time.time())],
            )

    async def mark_missing(self, kind, seen_since, max_share=0.05, *, lease_token=None):
        """After a complete full scan, flag rows amoCRM no longer returned as deleted.

        Rows are kept (``is_deleted`` in the payload), never removed, and the next
        upsert from amoCRM clears the flag. If more than ``max_share`` of the live
        rows would be flagged, the scan is distrusted and nothing changes.
        """
        counts = await self.sql(
            """SELECT COUNT(*) AS total,
                      COUNT(CASE WHEN observed_at < ? THEN 1 END) AS missing
               FROM parallel_crm_entities WHERE kind=?
               AND COALESCE(json_extract(payload,'$.is_deleted'),0)=0""", [seen_since, kind])
        total, missing = counts[0]["total"], counts[0]["missing"]
        if not missing:
            return {"marked": 0}
        # A wholly empty source is not evidence that even the last record disappeared.
        if missing == total or missing > max(1, int(total * max_share)):
            return {"marked": 0, "skipped": missing}
        marked = await self.sql(
            """UPDATE parallel_crm_entities SET payload=json_set(payload,'$.is_deleted',json('true'))
            WHERE kind=? AND observed_at<? AND COALESCE(json_extract(payload,'$.is_deleted'),0)=0
            AND (? IS NULL OR EXISTS (
                SELECT 1 FROM parallel_crm_lease WHERE id=1 AND token=? AND expires>=?
            )) RETURNING id""", [kind, seen_since, lease_token, lease_token, int(time.time())])
        return {"marked": len(marked)}

    async def get(self, kind, entity_id):
        rows = await self.sql(
            "SELECT payload FROM parallel_crm_entities WHERE kind=? AND id=?",
            [kind, entity_id],
        )
        return json.loads(rows[0]["payload"]) if rows else None

    # A lead belongs to a seller through its "Sotuvchi" select field: the
    # stored amoCRM payload holds the field's enum_id, so this filters in SQL.
    # Match seller_field.lead_seller_enum. Never parse a JSON-looking string as a field.
    _SINGLE_ENUM = """CASE WHEN json_type({col},'$.custom_fields_values')='array' THEN (
        SELECT CASE WHEN COUNT(*)=1 THEN MAX(
            CASE WHEN f.type='object' THEN CASE
                WHEN json_type(f.value,'$.field_id')='integer'
                 AND json_type(f.value,'$.values')='array'
                 AND json_array_length(f.value,'$.values')=1
                 AND json_type(f.value,'$.values[0].enum_id')='integer'
                 AND typeof(json_extract(f.value,'$.values[0].enum_id'))='integer'
                 AND json_extract(f.value,'$.values[0].enum_id')>0
                THEN json_extract(f.value,'$.values[0].enum_id')
            END END) END
        FROM json_each({col},'$.custom_fields_values') f
        WHERE CASE WHEN f.type!='object' THEN 1
            WHEN json_type(f.value,'$.field_id') IS NOT 'integer' THEN 1
            ELSE json_extract(f.value,'$.field_id')=? END
    ) END"""

    async def lead_review_counts(self, active_enums=None):
        from .assignment_review import review_counts
        return await review_counts(self, active_enums)

    def _field_clause(self, col, field_enum):
        if field_enum is None:
            return "", []
        field_id, enum_id = field_enum
        return " AND " + self._SINGLE_ENUM.format(col=col) + "=?", [field_id, enum_id]

    async def entity_filter(self, kind, query, field_enum, sales_gaps, active_enums):
        clause, extra = self._field_clause("payload", field_enum)
        if sales_gaps:
            from ..amocrm_pipeline_config import SALES_PIPELINE_ID
            from ..seller_field import SELLER_FIELD_ID
            if kind != "leads" or field_enum is not None:
                raise ValueError("invalid_review_scope")
            predicate = self._SINGLE_ENUM.format(col="payload")
            extra = [SALES_PIPELINE_ID, SELLER_FIELD_ID]
            if active_enums is None:
                predicate += " IS NULL"
            else:
                template = "COALESCE({seller},0) NOT IN (SELECT value FROM json_each(?))"
                predicate = template.format(seller=predicate)
                extra.append(json.dumps(active_enums))
            clause = (" AND json_extract(payload,'$.pipeline_id')=?"
                      " AND json_extract(payload,'$.status_id') NOT IN (142,143) AND " + predicate)
        if kind == "leads" and query.strip():
            found, words = "id IN (SELECT value FROM json_each(?))", [json.dumps(await matching_leads(self, query))]
        else:
            found, words = search.clause(kind, query)
        filters = found + clause
        if kind == "leads":
            where = "kind=? AND CASE WHEN " + LIVE_ROW + " THEN " + filters + " ELSE 0 END"
        else:
            where = "kind=? AND COALESCE(json_extract(payload,'$.is_deleted'),0)=0 AND " + filters
        params = [kind, *words, *extra]
        return where, params

    async def entities(self, kind, *, field_enum=None, limit=200, offset=0, query="",
                       sales_gaps=False, active_enums=None, pipeline_id=None, open_only=False):
        where, params = await self.entity_filter(kind, query, field_enum, sales_gaps, active_enums)
        if pipeline_id is not None:
            if kind != "leads":
                raise ValueError("invalid_pipeline_scope")
            where += " AND json_extract(payload,'$.pipeline_id')=?"
            params = params + [pipeline_id]
        if open_only:
            if kind != "leads":
                raise ValueError("invalid_pipeline_scope")
            where += " AND json_extract(payload,'$.status_id') NOT IN (142,143)"
        # ``where`` is built only from fixed SQL fragments; every value is a bound parameter.
        rows = await self.sql(
            "SELECT payload FROM parallel_crm_entities WHERE " + where  # nosec B608
            + " ORDER BY id DESC LIMIT ? OFFSET ?", params + [limit, offset],
        )
        found = [json.loads(row["payload"]) for row in rows]
        if offset == 0 and len(found) < limit:
            return found, len(found)
        total = await self.sql(
            "SELECT COUNT(*) AS n FROM parallel_crm_entities WHERE " + where,  # nosec B608
            params,
        )
        return found, total[0]["n"]

    def _operation_scope(self, field_enum, actor, actor_scope):
        # Transferring a lead does not transfer the previous seller's journal.
        if field_enum is None:
            return "", []
        clause, params = self._field_clause("e.payload", field_enum)
        if not actor_scope or not actor_scope.startswith("seller:"):
            return " AND 0", []
        condition = """ AND o.actor=? AND json_extract(o.base,'$.actor_scope')=?
            AND json_type(o.base,'$.seller_enum')='integer'
            AND json_extract(o.base,'$.seller_enum')=?
            AND EXISTS (SELECT 1 FROM parallel_crm_entities e
                WHERE e.kind='leads' AND e.id=o.lead_id
                AND {live}{seller})"""
        # Both fragments are fixed SQL. The actor and seller values stay bound.
        return condition.format(live=LIVE_ENTITY, seller=clause), [actor, actor_scope, field_enum[1], *params]

    async def operations(self, *, field_enum=None, actor=None, actor_scope=None):
        from .journal import page

        access = dict(field_enum=field_enum, actor=actor, actor_scope=actor_scope)
        return (await page(self, access))["operations"]

    async def operation(self, request_id, *, field_enum=None, actor=None, actor_scope=None):
        clause, params = self._operation_scope(field_enum, actor, actor_scope)
        rows = await self.sql(
            "SELECT o.* FROM parallel_crm_outbox o WHERE o.id=?" + clause,  # nosec B608
            [request_id, *params])
        return dict(rows[0]) if rows else None

    async def tasks_for(self, lead_id):
        rows = await self.sql(
            """SELECT payload FROM parallel_crm_entities
            WHERE kind='tasks' AND json_extract(payload,'$.entity_type')='leads'
            AND COALESCE(json_extract(payload,'$.is_deleted'),0)=0
            AND json_extract(payload,'$.entity_id')=?
            ORDER BY COALESCE(json_extract(payload,'$.is_completed'),0),
            json_extract(payload,'$.complete_till') LIMIT 100""", [lead_id],
        )
        return [json.loads(row["payload"]) for row in rows]

    async def notes_for(self, lead_id, limit=50):
        rows = await self.sql(
            """SELECT payload FROM parallel_crm_entities
            WHERE kind='notes' AND json_extract(payload,'$.entity_id')=?
            AND COALESCE(json_extract(payload,'$.is_deleted'),0)=0
            ORDER BY json_extract(payload,'$.created_at') DESC, id DESC LIMIT ?""",
            [lead_id, limit],
        )
        return [json.loads(row["payload"]) for row in rows]

    async def task_count(self, lead_id):
        rows = await self.sql(
            """SELECT COUNT(*) AS n FROM parallel_crm_entities
            WHERE kind='tasks' AND json_extract(payload,'$.entity_type')='leads'
            AND COALESCE(json_extract(payload,'$.is_deleted'),0)=0
            AND json_extract(payload,'$.entity_id')=?""", [lead_id],
        )
        return rows[0]["n"]

    async def enqueue(self, request_id, lead_id, actor, base, patch, *, actor_scope):
        base = {**base, "actor_scope": actor_scope}
        now = int(time.time())
        await self.sql(
            """INSERT INTO parallel_crm_outbox
            (id,lead_id,actor,base,patch,state,created_at,changed_at)
            VALUES(?,?,?,?,?,'queued',?,?)""",
            [request_id, lead_id, actor, json.dumps(base), json.dumps(patch), now, now],
        )
        return await self.operation(request_id)

    async def state(self, operation_id, state, reason=None):
        await self.sql(
            "UPDATE parallel_crm_outbox SET state=?,reason=?,changed_at=? WHERE id=?",
            [state, reason, int(time.time()), operation_id],
        )

    async def transition(self, operation_id, previous, state, reason=None):
        return bool(await self.sql(
            """UPDATE parallel_crm_outbox SET state=?,reason=?,changed_at=?
            WHERE id=? AND state=? RETURNING id""",
            [state, reason, int(time.time()), operation_id, previous],
        ))

    async def discard(self, operation_id, *, field_enum=None, actor=None, actor_scope=None):
        clause, params = self._operation_scope(field_enum, actor, actor_scope)
        return await self.sql(
            """UPDATE parallel_crm_outbox AS o SET state='discarded',reason='operator_discarded',
            changed_at=? WHERE id=? AND state IN ('queued','conflict','uncertain')"""
            + clause + " RETURNING id",  # nosec B608
            [int(time.time()), operation_id, *params],
        )

    async def lease(self, token):
        now = int(time.time())
        return bool(await self.sql(
            """INSERT INTO parallel_crm_lease(id,token,expires) VALUES(1,?,?)
            ON CONFLICT(id) DO UPDATE SET token=excluded.token,expires=excluded.expires
            WHERE parallel_crm_lease.expires<? OR parallel_crm_lease.token=excluded.token
            RETURNING token""", [token, now + 180, now],
        ))

    async def release(self, token):
        await self.sql("DELETE FROM parallel_crm_lease WHERE token=?", [token])

    async def recover(self):
        # Called only after acquiring the global sync lease.
        await self.sql(
            """UPDATE parallel_crm_outbox SET state='uncertain',
            reason='interrupted_write',changed_at=? WHERE state='sending'""",
            [int(time.time())],
        )

    async def due(self):
        rows = await self.sql(
            """SELECT * FROM parallel_crm_outbox WHERE state IN ('queued','uncertain')
            ORDER BY changed_at,id LIMIT 20"""
        )
        return [dict(row) for row in rows]
