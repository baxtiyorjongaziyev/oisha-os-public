"""Synthetic, isolated proposal writes. No external providers."""
import sqlite3
from contextlib import closing

import pytest

from src.db import Database, connection
from src.db.repositories.proposals import ProposalRepository


@pytest.fixture
async def proposals(tmp_path, monkeypatch):
    path = tmp_path / "synthetic.sqlite"
    with closing(sqlite3.connect(path)) as seed:
        seed.execute("PRAGMA journal_mode=WAL")
    monkeypatch.setattr(connection, "shared_path", lambda: path)
    db = Database()
    try:
        repo = ProposalRepository(db)
        await repo.init_table()
        yield repo, await db.get_connection()
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_failed_batch_rolls_back_inserts_and_occurrence_count(proposals):
    repo, shared = proposals
    await repo.save_proposal({"id": "existing", "title": "before"})
    await shared.execute("""
        CREATE TRIGGER fail_last BEFORE INSERT ON improvement_proposals
        WHEN NEW.id = 'fail'
        BEGIN SELECT RAISE(ABORT, 'synthetic batch failure'); END
    """)
    with pytest.raises(sqlite3.IntegrityError, match="synthetic batch failure"):
        await repo.save_proposals([
            {"id": "existing", "title": "after"}, {"id": "new"}, {"id": "fail"},
        ])
    original = await repo.get_proposal("existing")
    assert original["occurrence_count"] == 1
    assert original["title"] == "before"
    assert await repo.get_proposal("new") is None
    await repo.save_proposal({"id": "new"})
    assert await repo.get_proposal("new") is not None


@pytest.mark.asyncio
async def test_event_failure_rolls_back_transition_and_releases_writer(proposals):
    repo, shared = proposals
    await repo.save_proposal({"id": "synthetic"})
    await shared.execute("""
        CREATE TRIGGER fail_event BEFORE INSERT ON improvement_proposal_events
        BEGIN SELECT RAISE(ABORT, 'synthetic event failure'); END
    """)
    with pytest.raises(sqlite3.IntegrityError, match="synthetic event failure"):
        await repo.update_proposal_status("synthetic", "accepted")
    assert (await repo.get_proposal("synthetic"))["status"] == "proposed"
    await shared.execute("DROP TRIGGER fail_event")
    assert await repo.update_proposal_status("synthetic", "accepted")
    async with shared.execute("SELECT old_status, new_status FROM improvement_proposal_events") as c:
        assert [tuple(row) for row in await c.fetchall()] == [("proposed", "accepted")]


@pytest.mark.asyncio
async def test_shared_commit_cannot_publish_uncommitted_batch(proposals):
    repo, shared = proposals
    await repo.save_proposal({"id": "synthetic", "title": "before"})
    async with repo._write_connection() as tx:
        await tx.execute("UPDATE improvement_proposals SET title = 'partial'")
        await shared.commit()
        assert (await repo.get_proposal("synthetic"))["title"] == "before"
    assert (await repo.get_proposal("synthetic"))["title"] == "before"
