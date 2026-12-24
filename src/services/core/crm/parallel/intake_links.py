"""Recheck intake references against the mirror without disclosing any journal keys."""
import json
import logging
import time

from .lead_identity import LINK_STATUS
from .manual import ManualIntakeUnverified


# Both the atomic claim and the manager review use the same definition of a live link.
_LINK = f"""
CASE
  WHEN i.remote_id IS NULL THEN 'missing'
  WHEN typeof(i.remote_id)!='integer' OR i.remote_id<=0 THEN 'invalid'
  WHEN l.id IS NULL THEN 'missing'
  ELSE {LINK_STATUS}
END"""

# Only static fragments are interpolated below. Every value is a bound parameter.
_CLAIM_SQL = """INSERT INTO parallel_crm_intake AS i(fingerprint,payload,state,created_at)
    VALUES(?,?,'sending',?)
    ON CONFLICT(fingerprint) DO UPDATE SET payload=excluded.payload,
      state='sending',created_at=excluded.created_at,remote_id=NULL
    WHERE typeof(i.created_at)='integer' AND i.created_at>0 AND (
       (i.state='rejected' AND i.remote_id IS NULL)
       OR (i.state='verified' AND i.created_at < ? AND EXISTS (
            SELECT 1 FROM parallel_crm_entities l
            WHERE l.kind='leads' AND l.id=i.remote_id AND ({_LINK})='matched')))
    RETURNING fingerprint"""
_CLAIM = _CLAIM_SQL.format(_LINK=_LINK)

_CLASSIFY = f"""
CASE
  WHEN typeof(i.created_at)!='integer' OR i.created_at<=0 THEN 'invalid_record'
  WHEN i.state='verified' THEN {_LINK}
  WHEN i.state='uncertain' THEN 'uncertain'
  WHEN i.state='rejected' AND i.remote_id IS NULL THEN 'rejected'
  WHEN i.state='sending' AND i.remote_id IS NULL THEN 'sending'
  ELSE 'invalid_record'
END"""

_LOOKUP_SQL = """SELECT {_CLASSIFY} AS category, i.remote_id
    FROM parallel_crm_intake i
    LEFT JOIN parallel_crm_entities l ON l.kind='leads' AND l.id=i.remote_id
    WHERE i.fingerprint=?"""
_LOOKUP = _LOOKUP_SQL.format(_CLASSIFY=_CLASSIFY)


async def claim(store, fingerprint, raw, now):
    """Never erase a broken receipt when the ordinary five-minute retry window ends."""
    rows = await store.sql(_CLAIM, [fingerprint, raw, now, now - 300])
    if rows:
        return fingerprint, None
    previous = await store.sql(_LOOKUP, [fingerprint])
    if len(previous) == 1:
        row = previous[0]
        if row["category"] == "matched":
            return None, row["remote_id"]
        if row["category"] in ("uncertain", "sending"):
            return None, None
    # Returning a normal "no lead" here can trigger a different publication path.
    raise ManualIntakeUnverified


# Group shared references by deal inside SQLite. Multiple sources may legitimately
# reference one deal. Never send an ID, arbitrary state string or payload to the panel.
_SUMMARY_SQL = """WITH classified AS (
    SELECT {_CLASSIFY} AS category, i.remote_id, i.created_at
    FROM parallel_crm_intake i
    LEFT JOIN parallel_crm_entities l ON l.kind='leads' AND l.id=i.remote_id
), grouped AS (
    SELECT category, COUNT(*) AS receipts
    FROM classified WHERE category!='sending' OR created_at<=?
    GROUP BY category, CASE WHEN category='matched' THEN remote_id END
)
SELECT category, SUM(receipts) AS total, SUM(CASE WHEN receipts>1 THEN 1 ELSE 0 END) AS shared,
       NULL AS key, NULL AS value
FROM grouped GROUP BY category
UNION ALL
SELECT 'checkpoint',NULL,NULL,key,value FROM parallel_crm_meta
WHERE key IN (SELECT value FROM json_each(?))
  AND NOT EXISTS (SELECT 1 FROM parallel_crm_lease WHERE id=1)"""
_SUMMARY = _SUMMARY_SQL.format(_CLASSIFY=_CLASSIFY)


# The manager sees a comparison only when the same SQLite snapshot has a current
# lead checkpoint and no sync lease. Journal-only errors do not require that checkpoint.
def _covered(rows):
    from .reports import coverage_fresh

    try:
        return coverage_fresh({r["key"]: json.loads(r["value"]) for r in rows
                               if r["category"] == "checkpoint"}, ("leads",))
    except (ValueError, TypeError, AttributeError):
        return False


async def audit(store):
    from .reports import freshness_keys

    try:
        keys = ["sync", *freshness_keys(("leads",))]
        rows = await store.sql(_SUMMARY, [int(time.time()) - 900, json.dumps(keys)])
        links = dict(matched=0, missing=0, invalid=0, deleted=0)
        issues = {}
        shared = 0
        for row in rows:
            category = row["category"]
            if category in links:
                links[category] = row["total"]
                if category == "matched":
                    shared = row["shared"]
            elif category != "checkpoint":
                issues[category] = row["total"]
        return issues, {**links, "verified": sum(links.values()), "shared_deals": shared}, _covered(rows)
    except Exception as exc:
        logging.getLogger(__name__).warning("CRM intake check failed: %s", type(exc).__name__)
        return None, None, False


def exceptions(issues, links):
    if links is not None:
        if links["missing"]:
            issues["missing_lead"] = links["missing"]
        if links["invalid"]:
            issues["invalid_link"] = links["invalid"]
    return issues


async def summary(store, *, fresh):
    issues, links, covered = await audit(store)
    if not (fresh and covered):
        return issues, None
    return exceptions(issues, links), links
