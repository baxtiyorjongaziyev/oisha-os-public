"""Invalidate duplicate warnings when the mirror changes during a lookup."""
import json


# Sync also writes outside its final checkpoint. Manual intake can update a lead
# without moving a cursor at all. Advance a local counter in the writer's transaction.
SCHEMA = (
    """INSERT OR IGNORE INTO parallel_crm_meta(key,value) VALUES('phone_revision','0')""",
    """CREATE TRIGGER IF NOT EXISTS parallel_phone_insert
       AFTER INSERT ON parallel_crm_entities
       WHEN NEW.kind IN ('contacts','leads')
       BEGIN
           UPDATE parallel_crm_meta SET value=value+1 WHERE key='phone_revision';
       END""",
    """CREATE TRIGGER IF NOT EXISTS parallel_phone_update
       AFTER UPDATE OF payload,kind,id ON parallel_crm_entities
       WHEN (NEW.kind IN ('contacts','leads') OR OLD.kind IN ('contacts','leads'))
         AND (NEW.id != OLD.id OR NEW.kind != OLD.kind OR NEW.payload != OLD.payload)
       BEGIN
           UPDATE parallel_crm_meta SET value=value+1 WHERE key='phone_revision';
       END""",
    """CREATE TRIGGER IF NOT EXISTS parallel_phone_delete
       AFTER DELETE ON parallel_crm_entities
       WHEN OLD.kind IN ('contacts','leads')
       BEGIN
           UPDATE parallel_crm_meta SET value=value+1 WHERE key='phone_revision';
       END""",
)

KINDS = ("contacts", "leads")


async def checkpoint(store):
    """Only compare complete checkpoints. A stranded lease can mean a partial pull."""
    from .reports import coverage_fresh, freshness_keys

    keys = ["phone_revision", "sync", "account", *freshness_keys(KINDS)]
    rows = await store.sql(
        """SELECT key,value,COUNT(*) OVER () AS total FROM parallel_crm_meta
           WHERE key IN (SELECT value FROM json_each(?))
             AND NOT EXISTS (SELECT 1 FROM parallel_crm_lease WHERE id=1)""",
        [json.dumps(keys)],
    )
    if not rows or len(rows) != rows[0]["total"]:
        return None
    try:
        meta = {row["key"]: json.loads(row["value"]) for row in rows}
        revision = meta.get("phone_revision")
        if type(revision) is int and revision >= 0 and coverage_fresh(meta, KINDS):
            return meta
    except (ValueError, TypeError, AttributeError):
        return None
    return None
