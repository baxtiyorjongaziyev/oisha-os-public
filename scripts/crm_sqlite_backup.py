"""Private, verified online snapshots of the Hetzner CRM mirror only."""
from contextlib import closing
from datetime import UTC, datetime
import os
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory

SOURCE = Path(__file__).resolve().parents[1] / "data/crm-mirror/mirror.sqlite"
DEST = Path("/home/deploy/oisha-backups/crm-mirror")


def snapshot(source, folder, now):
    if source.is_symlink() or not source.is_file():
        raise FileNotFoundError("Missing CRM mirror")
    folder.mkdir(parents=True, mode=0o700, exist_ok=True)
    if folder.is_symlink() or folder.stat().st_mode & 0o077 or folder.stat().st_uid != os.getuid():
        raise PermissionError("Expected a private backup directory")
    target = folder / now.astimezone(UTC).strftime("mirror-%Y-%m-%d.sqlite")
    with TemporaryDirectory(dir=folder) as tmp:
        path = Path(tmp) / "snapshot.sqlite"
        path.touch(mode=0o600)
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as src:
            with closing(sqlite3.connect(path)) as dst:
                src.backup(dst, pages=128, sleep=0.1)
                dst.execute("PRAGMA journal_mode=DELETE")
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as check:
            if check.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError("CRM mirror integrity check failed")
            if not check.execute("SELECT 1 FROM parallel_crm_entities LIMIT 1").fetchone():
                raise ValueError("Empty mirror")
            check.execute("SELECT id, state FROM parallel_crm_outbox LIMIT 1")
        with path.open("rb") as file:
            os.fsync(file.fileno())
        os.replace(path, target)
    history = sorted(p for p in folder.iterdir()
                     if re.fullmatch(r"mirror-\d{4}-\d{2}-\d{2}\.sqlite", p.name))
    for old in history[:-14]:
        if old < target:
            old.unlink()
    return target


if __name__ == "__main__":
    snapshot(SOURCE, DEST, datetime.now(UTC))
    print("CRM mirror backup verified")
