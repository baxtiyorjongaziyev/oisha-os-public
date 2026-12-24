"""
ProposalRepository implementation.
"""
from __future__ import annotations

import datetime
import json
import logging
from contextlib import asynccontextmanager
from dataclasses import asdict, is_dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence

import aiosqlite

from src.db.connection import PrimaryConnection
from src.db.repositories.base import BaseRepository
from src.db.repositories.proposals.constants import (
    ALLOWED_TRANSITIONS,
    VALID_STATUSES,
)
from src.db.repositories.proposals.schema import (
    init_proposal_tables,
    rename_away_incompatible_legacy_table,
)

logger = logging.getLogger(__name__)


class ProposalRepository(BaseRepository):
    """Deduplicated proposal storage with auditable status transitions."""

    def __init__(self, database_or_manager):
        database = (
            database_or_manager
            if hasattr(database_or_manager, "get_connection")
            else None
        )
        conn_manager = getattr(database_or_manager, "conn_manager", database_or_manager)
        super().__init__(conn_manager)
        if database is not None:
            self.set_connection_factory(database.get_connection)

    async def _rename_away_incompatible_legacy_table(self, conn) -> None:
        await rename_away_incompatible_legacy_table(self, conn)

    async def init_table(self) -> None:
        await init_proposal_tables(self)

    @staticmethod
    def _as_dict(proposal: Any) -> Dict[str, Any]:
        if isinstance(proposal, dict):
            return dict(proposal)
        if hasattr(proposal, "to_dict"):
            return dict(proposal.to_dict())
        if is_dataclass(proposal):
            return asdict(proposal)
        raise TypeError("proposal must be a dict or dataclass-like object")

    @staticmethod
    def _json_value(value: Any, fallback: Any) -> str:
        if isinstance(value, str):
            return value
        return json.dumps(value if value is not None else fallback, ensure_ascii=False)

    @classmethod
    def _values(cls, proposal: Any, now: str) -> tuple:
        data = cls._as_dict(proposal)
        proposal_id = str(data.get("id") or "").strip()
        if not proposal_id:
            raise ValueError("proposal id is required")
        status = str(data.get("status") or "proposed")
        if status not in VALID_STATUSES:
            raise ValueError(f"invalid proposal status: {status}")
        created_at = str(data.get("created_at") or now)
        fingerprint = str(data.get("fingerprint") or proposal_id.removeprefix("DIAG-"))
        return (
            proposal_id,
            fingerprint,
            str(data.get("category") or "unknown"),
            str(data.get("severity") or "medium"),
            str(data.get("title") or "Nomsiz taklif"),
            str(data.get("problem") or ""),
            str(data.get("proposed_solution") or ""),
            cls._json_value(data.get("affected_files"), []),
            str(data.get("estimated_effort") or "1h"),
            str(data.get("suggested_agent") or "Coordinator"),
            cls._json_value(data.get("evidence"), {}),
            status,
            created_at,
            created_at,
            now,
            data.get("deferred_until"),
            data.get("resolved_at"),
            data.get("resolved_by"),
            data.get("rejection_reason"),
        )

    @asynccontextmanager
    async def _write_connection(self):
        """Isolate multi-statement writes from commits by other users of the shared connection."""
        conn = await self._get_conn()
        if not isinstance(conn, PrimaryConnection):
            yield conn
            return
        uri = self.conn_manager.primary.as_uri() + "?mode=rw"
        async with aiosqlite.connect(uri, uri=True, timeout=15, isolation_level=None) as tx:
            await tx.execute("BEGIN IMMEDIATE")
            try:
                yield tx
            finally:
                if tx.in_transaction:
                    await tx.rollback()

    async def save_proposal(self, proposal: Any) -> None:
        await self.save_proposals([proposal])

    async def save_proposals(self, proposals: Iterable[Any]) -> None:
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        values = [self._values(proposal, now) for proposal in proposals]
        if not values:
            return

        sql = """
            INSERT INTO improvement_proposals
            (id, fingerprint, category, severity, title, problem,
             proposed_solution, affected_files, estimated_effort,
             suggested_agent, evidence, status, created_at, first_seen_at,
             last_seen_at, occurrence_count, deferred_until, resolved_at,
             resolved_by, rejection_reason)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                fingerprint = excluded.fingerprint,
                category = excluded.category,
                severity = excluded.severity,
                title = excluded.title,
                problem = excluded.problem,
                proposed_solution = excluded.proposed_solution,
                affected_files = excluded.affected_files,
                estimated_effort = excluded.estimated_effort,
                suggested_agent = excluded.suggested_agent,
                evidence = excluded.evidence,
                last_seen_at = excluded.last_seen_at,
                occurrence_count = improvement_proposals.occurrence_count + 1
        """
        async with self._write_connection() as conn:
            try:
                for item in values:
                    await conn.execute(sql, item)
                await conn.commit()
            except Exception:
                logger.error("Exception handled in %s", __name__, exc_info=True)
                rollback = getattr(conn, "rollback", None)
                if rollback is not None:
                    await rollback()
                raise

    async def get_proposal(self, proposal_id: str) -> Optional[Dict[str, Any]]:
        row = await self._fetch_one(
            "SELECT * FROM improvement_proposals WHERE id = ?", (proposal_id,)
        )
        return self._deserialize(row) if row else None

    async def get_proposals(
        self,
        status: Optional[str] = None,
        severity: Optional[str] = None,
        limit: int = 50,
        statuses: Optional[Sequence[str]] = None,
        actionable_only: bool = False,
    ) -> List[Dict[str, Any]]:
        conditions: List[str] = []
        params: List[Any] = []
        selected_statuses = list(statuses or ([] if status is None else [status]))
        for candidate in selected_statuses:
            if candidate not in VALID_STATUSES:
                raise ValueError(f"invalid proposal status: {candidate}")
        if selected_statuses:
            placeholders = ",".join("?" for _ in selected_statuses)
            conditions.append(f"status IN ({placeholders})")
            params.extend(selected_statuses)
        if severity:
            conditions.append("severity = ?")
            params.append(severity)
        if actionable_only:
            conditions.append(
                "(status != 'deferred' OR deferred_until IS NULL OR deferred_until <= ?)"
            )
            params.append(datetime.datetime.now(datetime.timezone.utc).isoformat())

        query = "SELECT * FROM improvement_proposals"
        if conditions:
            query += " WHERE " + " AND ".join(conditions)
        query += (
            " ORDER BY CASE severity "
            "WHEN 'critical' THEN 0 WHEN 'high' THEN 1 "
            "WHEN 'medium' THEN 2 ELSE 3 END, last_seen_at DESC LIMIT ?"
        )
        params.append(max(1, min(int(limit), 200)))
        rows = await self._fetch_all(query, tuple(params))
        return [self._deserialize(row) for row in rows]

    @staticmethod
    async def _changed(conn, cursor) -> bool:
        rowcount = getattr(cursor, "rowcount", None)
        if rowcount in (None, -1):
            changes_cursor = await conn.execute("SELECT changes()")
            changes_row = await changes_cursor.fetchone()
            if isinstance(changes_row, dict):
                rowcount = int(next(iter(changes_row.values()), 0) or 0)
            else:
                rowcount = int(changes_row[0] if changes_row else 0)
        return int(rowcount or 0) != 0

    async def update_proposal_status(
        self,
        proposal_id: str,
        status: str,
        resolved_by: Optional[str] = None,
        rejection_reason: Optional[str] = None,
        deferred_until: Optional[str] = None,
        note: Optional[str] = None,
    ) -> bool:
        if status not in VALID_STATUSES:
            raise ValueError(f"invalid proposal status: {status}")
        current = await self.get_proposal(proposal_id)
        if not current:
            return False
        old_status = str(current.get("status") or "proposed")
        if status == old_status or status not in ALLOWED_TRANSITIONS.get(
            old_status, set()
        ):
            return False

        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        terminal = status in {"done", "rejected"}
        async with self._write_connection() as conn:
            cursor = await conn.execute(
                """
                UPDATE improvement_proposals
                SET status = ?, deferred_until = ?,
                    resolved_at = ?, resolved_by = ?, rejection_reason = ?
                WHERE id = ? AND status = ?
                """,
                (
                    status,
                    deferred_until if status == "deferred" else None,
                    now if terminal else None,
                    resolved_by,
                    rejection_reason,
                    proposal_id,
                    old_status,
                ),
            )
            if not await self._changed(conn, cursor):
                rollback = getattr(conn, "rollback", None)
                if rollback is not None:
                    await rollback()
                return False
            await conn.execute(
                """
                INSERT INTO improvement_proposal_events
                (proposal_id, old_status, new_status, actor_id, note, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (proposal_id, old_status, status, resolved_by, note, now),
            )
            await conn.commit()
            return True

    async def get_stats(self, days: int = 7) -> Dict[str, int]:
        safe_days = max(1, min(int(days), 365))
        since = (
            datetime.datetime.now(datetime.timezone.utc)
            - datetime.timedelta(days=safe_days)
        ).isoformat()
        rows = await self._fetch_all(
            """
            SELECT status, COUNT(*) AS cnt
            FROM improvement_proposals
            WHERE first_seen_at > ?
            GROUP BY status
            """,
            (since,),
        )
        stats = {
            str(row["status"]): int(row["cnt"]) for row in rows if isinstance(row, dict)
        }
        stats["total"] = sum(stats.values())
        return stats

    @classmethod
    def _deserialize(cls, row: Dict[str, Any]) -> Dict[str, Any]:
        data = dict(row)
        for key, fallback in (("affected_files", []), ("evidence", {})):
            value = data.get(key)
            if isinstance(value, str):
                try:
                    data[key] = json.loads(value)
                except (json.JSONDecodeError, TypeError):
                    data[key] = fallback
            elif value is None:
                data[key] = fallback
        return data
