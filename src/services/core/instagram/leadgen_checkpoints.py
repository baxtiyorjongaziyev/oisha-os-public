"""Consult active and archived evidence for Meta intake only."""
from dataclasses import dataclass

from .leadgen_history import LedgerUnavailable


class DeliveryReview(LedgerUnavailable):
    """Existing evidence is insufficient or contradictory. Leave the event unclaimed."""


@dataclass(frozen=True)
class IntakeStatus:
    lead_id: int
    complete: bool
    archived: bool


def intake_status(event_id: str) -> IntakeStatus | None:
    """Use one SQLite snapshot even when cleanup moves a row during lookup."""
    from .leadgen_delivery import _connection

    params = (str(event_id),)
    with _connection() as db:
        db.execute("BEGIN")
        tables = {row[0] for row in db.execute(
            """SELECT name FROM sqlite_master WHERE type='table'
               AND name IN ('deliveries_archive','meta_crm_receipts')"""
        )}
        current = db.execute(
            """SELECT lead_id,amocrm_ok,sheets_ok,telegram_ok FROM deliveries
               WHERE leadgen_id=?""", params,
        ).fetchone()
        archived = None
        if "deliveries_archive" in tables:
            archived = db.execute(
                """SELECT lead_id,amocrm_ok,sheets_ok,telegram_ok FROM deliveries_archive
                   WHERE leadgen_id=?""", params,
            ).fetchone()
        rows = [r for r in (current, archived) if r is not None]
        if not rows:
            return None
        lead = rows[0][0]
        if type(lead) is not int or lead <= 0 or any(r[0] != lead or r[1] != 1 for r in rows):
            raise DeliveryReview("Unconfirmed or conflicting delivery")
        if "meta_crm_receipts" in tables:
            target = db.execute(
                "SELECT lead_id FROM meta_crm_receipts WHERE leadgen_id=?", params,
            ).fetchone()
            if target and target[0] is not None and target[0] != lead:
                raise DeliveryReview("Reservation and checkpoint disagree")
        complete = all(r[2] == 1 and r[3] == 1 for r in rows)
        return IntakeStatus(lead, complete, archived is not None)
