"""Kunlik baza zaxirasi: toʻliq nusxa, qator soni, eski nusxalarni oʻchirish."""
import gzip
import hashlib
import os
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from scripts import db_backup


@pytest.fixture(autouse=True)
def _no_config_copy(monkeypatch):
    """Bu fayl faqat baza nusxasini tekshiradi; sozlamalar nusxasi alohida testda."""
    monkeypatch.setattr(db_backup, "backup_config", lambda: True)


def make_source(path: Path, rows: int = 2500) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE leads (id INTEGER PRIMARY KEY, name TEXT, note TEXT)")
    conn.execute("CREATE TABLE kv (k TEXT PRIMARY KEY, v TEXT) WITHOUT ROWID")
    conn.execute("CREATE INDEX leads_name ON leads(name)")
    conn.executemany("INSERT INTO leads(name, note) VALUES (?, ?)",
                     [(f"Mijoz {i}", "x" * (i % 7)) for i in range(rows)])
    conn.executemany("INSERT INTO kv VALUES (?, ?)", [(f"k{i}", str(i)) for i in range(1203)])
    conn.commit()
    return conn


def restored(path: Path, tmp: Path) -> sqlite3.Connection:
    out = tmp / "restored.sqlite"
    with gzip.open(path, "rb") as fin, open(out, "wb") as fout:
        fout.write(fin.read())
    return sqlite3.connect(out)


def test_full_copy_matches_source(tmp_path):
    src = make_source(tmp_path / "src.db")
    final = db_backup.run(lambda: src, folder=tmp_path / "bak", clock=lambda: 1_765_000_000)
    assert final.name.startswith("oisha-db-") and final.suffix == ".gz"
    copy = restored(final, tmp_path)
    assert copy.execute("SELECT COUNT(*) FROM leads").fetchone()[0] == 2500
    assert copy.execute("SELECT COUNT(*) FROM kv").fetchone()[0] == 1203
    assert copy.execute("SELECT name FROM leads WHERE id = 1777").fetchone()[0] == "Mijoz 1776"
    assert copy.execute("SELECT name FROM sqlite_master WHERE name='leads_name'").fetchone()
    assert not list((tmp_path / "bak").glob(".*tmp"))


def test_keeps_only_last_copies(tmp_path, monkeypatch):
    monkeypatch.setenv("OISHA_DB_BACKUP_KEEP", "3")
    make_source(tmp_path / "src.db", rows=10).close()
    for day in range(6):
        db_backup.run(lambda: sqlite3.connect(tmp_path / "src.db"), folder=tmp_path / "bak", clock=lambda d=day: 1_765_000_000 + d * 86400)
    names = sorted(p.name for p in (tmp_path / "bak").glob("oisha-db-*.sqlite.gz"))
    assert len(names) == 3


def test_short_copy_fails_and_leaves_no_file(tmp_path, monkeypatch):
    src = make_source(tmp_path / "src.db", rows=50)
    monkeypatch.setattr(db_backup, "copy_table", lambda *a, **k: 1)
    with pytest.raises(RuntimeError):
        db_backup.run(lambda: src, folder=tmp_path / "bak", clock=lambda: 1_765_000_000)
    assert list((tmp_path / "bak").iterdir()) == []


def test_failure_sends_one_plain_message(monkeypatch):
    sent = []
    monkeypatch.setenv("BOT_TOKEN", "t")
    monkeypatch.setenv("OWNER_ID", "1")
    monkeypatch.setattr(db_backup, "run", lambda: (_ for _ in ()).throw(RuntimeError("serverda joy kam (1 GB dan kam)")))
    monkeypatch.setattr(db_backup.requests, "post", lambda url, json, timeout: sent.append(json["text"]))
    assert db_backup.main() == 1
    assert len(sent) == 1 and "zaxira nusxasi olinmadi" in sent[0] and "joy kam" in sent[0]


@pytest.fixture(autouse=True)
def isolated_upload_locks(tmp_path, monkeypatch):
    monkeypatch.setenv("OISHA_DB_BACKUP_DIR", str(tmp_path / "backup-work"))


class _Exec:
    def __init__(self, value):
        self.value = value

    def execute(self):
        return self.value


class FakeFiles:
    """Drive v3 files() resursining kichik oʻxshashi (faqat testlar uchun)."""

    def __init__(self, corrupt=False):
        self.items = {}
        self.n = 0
        self.corrupt = corrupt

    def _new(self, meta):
        self.n += 1
        fid = f"id{self.n}"
        self.items[fid] = {"id": fid, "trashed": False, **meta}
        return fid

    def list(self, q, **_):
        parent = q.split("'")[1]
        out = [f for f in self.items.values()
               if parent in f.get("parents", []) and not f["trashed"]]
        if "name = '" in q:
            name = q.split("name = '")[1].split("'")[0]
            out = [f for f in out if f["name"] == name]
        if "mimeType = " in q:
            out = [f for f in out if f.get("mimeType") == db_backup.FOLDER_MIME]
        return _Exec({"files": [dict(f) for f in out]})

    def create(self, body, media_body=None, **_):
        meta = dict(body)
        if media_body is not None:
            data = Path(media_body._filename).read_bytes()
            meta["sha256Checksum"] = "bad" if self.corrupt else hashlib.sha256(data).hexdigest()
            meta["size"] = str(len(data))
        fid = self._new(meta)
        return _Exec({"id": fid, "sha256Checksum": meta.get("sha256Checksum"),
                      "size": meta.get("size")})

    def get(self, fileId, **_):
        return _Exec(dict(self.items[fileId]))

    def update(self, fileId, body, **_):
        self.items[fileId].update(body)
        return _Exec({"id": fileId})


class LateChecksumFiles(FakeFiles):
    """Drive baʼzan yaratish javobida SHA-256 ni bermaydi: keyin oʻqiladi."""

    def create(self, body, media_body=None, **kw):
        res = super().create(body, media_body, **kw).execute()
        return _Exec({"id": res["id"]})


class FakeDrive:
    def __init__(self, corrupt=False):
        self._files = FakeFiles(corrupt)

    def files(self):
        return self._files


def _live(drive, folder_name=db_backup.DRIVE_FOLDER_NAME):
    folders = [f for f in drive._files.items.values() if f["name"] == folder_name]
    assert len(folders) == 1
    fid = folders[0]["id"]
    return sorted(f["name"] for f in drive._files.items.values()
                  if fid in f.get("parents", []) and not f["trashed"])


def test_drive_upload_makes_folder_once_and_keeps_last(tmp_path):
    drive = FakeDrive()
    for day in range(1, 11):
        p = tmp_path / f"oisha-db-2026-12-{day:02d}.sqlite.gz"
        p.write_bytes(f"nusxa {day}".encode())
        db_backup.drive_upload(drive, p, "ROOT", keep=7)
    names = _live(drive)
    assert len(names) == 7
    assert names[0] == "oisha-db-2026-12-04.sqlite.gz"
    assert names[-1] == "oisha-db-2026-12-10.sqlite.gz"


def test_drive_upload_same_day_twice_keeps_one(tmp_path):
    drive = FakeDrive()
    p = tmp_path / "oisha-db-2026-12-16.sqlite.gz"
    p.write_bytes(b"birinchi")
    db_backup.drive_upload(drive, p, "ROOT", keep=7)
    db_backup.drive_upload(drive, p, "ROOT", keep=7)  # bir xil: qayta yuklanmaydi
    p.write_bytes(b"ikkinchi")
    db_backup.drive_upload(drive, p, "ROOT", keep=7)  # yangisi: eskisi savatga
    assert _live(drive) == ["oisha-db-2026-12-16.sqlite.gz"]
    assert drive._files.n == 3  # papka + 2 ta yuklash


def test_drive_upload_rejects_mismatched_copy(tmp_path):
    p = tmp_path / "oisha-db-2026-12-16.sqlite.gz"
    p.write_bytes(b"data")
    with pytest.raises(RuntimeError, match="mos kelmadi"):
        db_backup.drive_upload(FakeDrive(corrupt=True), p, "ROOT", keep=7)


def test_drive_failure_sends_plain_message(tmp_path, monkeypatch):
    p = tmp_path / "oisha-db-2026-12-16.sqlite.gz"
    p.write_bytes(b"data")
    monkeypatch.setattr(db_backup, "run", lambda: p)
    monkeypatch.setenv("GDRIVE_OFFLOAD_FOLDER_ID", "ROOT")
    monkeypatch.setattr(db_backup, "drive_service",
                        lambda: (_ for _ in ()).throw(RuntimeError("Drive ulanishi ishlamadi")))
    sent = []
    monkeypatch.setattr(db_backup, "_send", sent.append)
    assert db_backup.main() == 1
    assert len(sent) == 1 and "Google Driveʼga yuklanmadi" in sent[0]
    assert "Serverdagi nusxa joyida" in sent[0]
    assert "Drive ulanishi ishlamadi" in sent[0]


def test_drive_can_be_switched_off(tmp_path, monkeypatch):
    p = tmp_path / "x.sqlite.gz"
    p.write_bytes(b"d")
    monkeypatch.setenv("OISHA_DB_BACKUP_DRIVE", "0")
    db_backup.send_to_drive(p, service_fn=lambda: pytest.fail("chaqirilmasligi kerak"))


def test_drive_upload_reads_checksum_later_if_missing(tmp_path):
    drive = FakeDrive()
    drive._files = LateChecksumFiles()
    p = tmp_path / "oisha-db-2026-12-16.sqlite.gz"
    p.write_bytes(b"data")
    db_backup.drive_upload(drive, p, "ROOT", keep=7)
    assert _live(drive) == ["oisha-db-2026-12-16.sqlite.gz"]


@pytest.fixture
def local_source(tmp_path, monkeypatch):
    path = tmp_path / "synthetic shared database.sqlite"
    monkeypatch.setitem(sys.modules, "src.local_storage", SimpleNamespace(shared_path=lambda: path))
    monkeypatch.setitem(sys.modules, "libsql", None)
    return path


def test_local_snapshot_includes_wal_and_preserves_rowids(tmp_path, local_source):
    src = make_source(local_source, rows=3)
    try:
        src.execute("PRAGMA journal_mode=WAL")
        src.execute("PRAGMA wal_autocheckpoint=0")
        src.execute("PRAGMA user_version=13")
        src.execute("CREATE TABLE marker(name TEXT)")
        src.execute("INSERT INTO marker(rowid,name) VALUES(77,'synthetic')")
        src.commit()
        src.execute("DELETE FROM marker")  # uncommitted
        final = db_backup.run(folder=tmp_path / "bak")
    finally:
        src.close()
    if os.name == "posix":
        assert final.stat().st_mode & 0o077 == 0
    copy = restored(final, tmp_path)
    try:
        assert copy.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert copy.execute("PRAGMA journal_mode").fetchone() == ("delete",)
        assert copy.execute("PRAGMA user_version").fetchone() == (13,)
        assert copy.execute("SELECT rowid,name FROM marker").fetchall() == [(77, "synthetic")]
        assert copy.execute("SELECT COUNT(*) FROM kv").fetchone() == (1203,)
    finally:
        copy.close()


def test_missing_or_empty_local_source_preserves_previous_snapshot(tmp_path, local_source):
    folder = tmp_path / "bak"
    make_source(local_source, rows=3).close()
    final = db_backup.run(folder=folder, clock=lambda: 1_765_000_000)
    previous = final.read_bytes()
    local_source.unlink()
    with pytest.raises((FileNotFoundError, sqlite3.OperationalError)):
        db_backup.run(folder=folder, clock=lambda: 1_765_000_000)
    assert not local_source.exists()
    sqlite3.connect(local_source).close()
    with pytest.raises(RuntimeError):
        db_backup.run(folder=folder, clock=lambda: 1_765_000_000)
    assert list(folder.iterdir()) == [final]
    assert final.read_bytes() == previous


def test_missing_shared_path_and_turso_env_raises_clear_error(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "src.local_storage", SimpleNamespace(shared_path=lambda: None))
    monkeypatch.delenv("TURSO_DATABASE_URL", raising=False)
    monkeypatch.delenv("TURSO_AUTH_TOKEN", raising=False)
    with pytest.raises(RuntimeError, match="Mahalliy SQLite bazasi sozlanmagan"):
        db_backup.run(folder=tmp_path / "bak", clock=lambda: 1_765_000_000)
