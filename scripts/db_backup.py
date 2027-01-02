"""Har kecha Oisha bazasining alohida nusxasi serverga.

Mahalliy asosiy SQLite bazasidan (`main.sqlite`) yaxlit nusxa olinadi.
Tekshirilgan fayl ``.sqlite.gz`` shaklida siqiladi va oxirgi
``OISHA_DB_BACKUP_KEEP`` (standart 14) nusxa saqlanadi.

Asosiy baza faqat oʻqish uchun ochiladi.
Muvaffaqiyatda jim; xato boʻlsa egasiga bitta Telegram xabari.

Serverdagi nusxadan keyin u egasining Google Driveʼidagi "Oisha baza
zaxirasi" papkasiga ham yuklanadi (Oishaʼning mavjud Drive ulanishi orqali),
SHA-256 bilan tekshiriladi va Driveʼda oxirgi ``OISHA_DB_BACKUP_DRIVE_KEEP``
(standart 30) nusxa qoladi; eskilari Drive savatiga tushadi.
Server sozlamalari ham shifrlanib oʻsha papkaga boradi (``config_backup.py``).

Muhit: OISHA_SHARED_SQLITE_PATH (yoki /etc/oisha/primary-sqlite.path),
OISHA_DB_BACKUP_DIR, GDRIVE_OFFLOAD_FOLDER_ID
(+ GDRIVE_AUTH_MODE/GDRIVE_OAUTH_TOKEN_FILE),
OISHA_DB_BACKUP_DRIVE=0 Driveʼni oʻchiradi,
BOT_TOKEN va CRM_MIRROR_REPORT_CHAT_ID yoki OWNER_ID.
"""
from __future__ import annotations

from contextlib import closing
import gzip
import hashlib
import os
import shutil
import sqlite3
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory

import requests

BATCH = 1000
SKIP_PREFIXES = ("sqlite_", "libsql_", "_litestream")
DEFAULT_DIR = "/home/deploy/oisha-backups/db"
MIN_FREE_BYTES = 1024 ** 3
DRIVE_FOLDER_NAME = "Oisha baza zaxirasi"
FOLDER_MIME = "application/vnd.google-apps.folder"
COPY_KINDS = (("oisha-db-", ".sqlite.gz"), ("oisha-config-", ".p7m"), ("oisha-private-", ".p7m"))


def keep_count() -> int:
    try:
        return max(3, min(int(os.environ.get("OISHA_DB_BACKUP_KEEP", "14")), 60))
    except ValueError:
        return 14


def _rows(conn, sql, params=()):
    cur = conn.execute(sql, params)
    return list(cur.fetchall())


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def schema(src) -> tuple[list[tuple[str, str]], list[str]]:
    """Jadvallar (nom, CREATE) va qolgan obyektlar (index, view, trigger)."""
    tables, others = [], []
    for kind, name, sql in _rows(src, "SELECT type, name, sql FROM sqlite_master "
                                      "WHERE sql IS NOT NULL ORDER BY type='table' DESC, name"):
        if name.startswith(SKIP_PREFIXES):
            continue
        if kind == "table":
            tables.append((name, sql))
        else:
            others.append(sql)
    return tables, others


def copy_table(src, dst, name: str, create_sql: str = "") -> int:
    """Copies one table in batches. Rowid tables page by rowid, so rows added
    while the copy runs neither shift pages nor get read twice."""
    q = _quote(name)
    cols = [row[1] for row in _rows(src, f"PRAGMA table_info({q})")]
    marks = ",".join("?" * len(cols))
    col_list = ",".join(_quote(c) for c in cols)
    insert = f"INSERT INTO {q} ({col_list}) VALUES ({marks})"
    copied = 0
    if "WITHOUT ROWID" not in create_sql.upper():
        last = None
        while True:
            if last is None:
                batch = _rows(src, f"SELECT rowid, {col_list} FROM {q} ORDER BY rowid LIMIT ?", (BATCH,))
            else:
                batch = _rows(src, f"SELECT rowid, {col_list} FROM {q} WHERE rowid > ? "
                                   "ORDER BY rowid LIMIT ?", (last, BATCH))
            if not batch:
                return copied
            dst.executemany(insert, [tuple(r)[1:] for r in batch])
            copied += len(batch)
            last = batch[-1][0]
            if len(batch) < BATCH:
                return copied
    offset = 0
    while True:
        batch = _rows(src, f"SELECT {col_list} FROM {q} LIMIT ? OFFSET ?", (BATCH, offset))
        if not batch:
            return copied
        dst.executemany(insert, [tuple(r) for r in batch])
        copied += len(batch)
        offset += len(batch)
        if len(batch) < BATCH:
            return copied


def dump(src, target: Path) -> dict[str, int]:
    """Butun bazani ``target`` SQLite faylga koʻchiradi va qator sonini tekshiradi."""
    tables, others = schema(src)
    if not tables:
        raise RuntimeError("bazada jadval topilmadi")
    counts: dict[str, int] = {}
    dst = sqlite3.connect(target)
    try:
        for name, sql in tables:
            dst.execute(sql)
            expected = _rows(src, f"SELECT COUNT(*) FROM {_quote(name)}")[0][0]
            copied = copy_table(src, dst, name, sql)
            if copied < expected:
                raise RuntimeError(f"{name}: {copied} ta koʻchdi, bazada {expected} ta")
            counts[name] = copied
        for sql in others:
            try:
                dst.execute(sql)
            except sqlite3.Error:
                pass  # index/view qayta yaratilmasa ham maʼlumot butun
        dst.commit()
        check = dst.execute("PRAGMA integrity_check").fetchone()[0]
        if check != "ok":
            raise RuntimeError("nusxa fayli butun emas")
    finally:
        dst.close()
    return counts


def compress(raw: Path, final: Path) -> None:
    tmp = raw.with_suffix(".part")
    with open(raw, "rb") as fin, gzip.open(tmp, "wb", compresslevel=6) as fout:
        shutil.copyfileobj(fin, fout, 1024 * 1024)
    tmp.chmod(0o600)
    os.replace(tmp, final)


def prune(folder: Path, keep: int) -> list[Path]:
    files = sorted(folder.glob("oisha-db-*.sqlite.gz"))
    old = files[:-keep] if len(files) > keep else []
    for path in old:
        path.unlink()
    return old


def _connect_turso():
    import libsql  # type: ignore[import]

    from src.db_helpers import normalize_turso_url

    url = normalize_turso_url(os.environ["TURSO_DATABASE_URL"].strip())
    token = os.environ.get("TURSO_AUTH_TOKEN", "").strip()
    return libsql.connect(url, auth_token=token) if token else libsql.connect(url)


def _local_snapshot(path: Path, raw: Path) -> None:
    """Read committed pages including WAL without racing the live writers."""
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as src:
        with closing(sqlite3.connect(raw)) as dst:
            src.backup(dst, pages=128, sleep=0.1)
            if dst.execute("PRAGMA journal_mode=DELETE").fetchone() != ("delete",):
                raise RuntimeError("SQLite snapshot requires external files")
    with closing(sqlite3.connect(raw.as_uri() + "?mode=ro", uri=True)) as check:
        if check.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise RuntimeError("SQLite snapshot failed integrity check")
        if not check.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name NOT GLOB 'sqlite_*' LIMIT 1"
        ).fetchone():
            raise RuntimeError("SQLite snapshot has no user tables")


def _copy_source(raw: Path, connect_fn) -> None:
    if connect_fn is None:
        from src.local_storage import shared_path

        path = shared_path()
        if path is not None:
            _local_snapshot(path, raw)
            return
        if not os.environ.get("TURSO_DATABASE_URL", "").strip():
            raise RuntimeError(
                "Mahalliy SQLite bazasi sozlanmagan "
                "(/etc/oisha/primary-sqlite.path yoki OISHA_SHARED_SQLITE_PATH)"
            )
        connect_fn = _connect_turso
    with closing(connect_fn()) as src:
        dump(src, raw)


def run(connect_fn=None, folder: Path | None = None, clock=time.time) -> Path:
    folder = folder or Path(os.environ.get("OISHA_DB_BACKUP_DIR", DEFAULT_DIR))
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if shutil.disk_usage(folder).free < MIN_FREE_BYTES:
        raise RuntimeError("serverda joy kam (1 GB dan kam)")
    day = time.strftime("%Y-%m-%d", time.gmtime(clock() + 5 * 3600))
    final = folder / f"oisha-db-{day}.sqlite.gz"
    with TemporaryDirectory(dir=folder) as scratch:
        raw = Path(scratch).resolve() / "snapshot.sqlite"
        _copy_source(raw, connect_fn)
        compress(raw, final)
    prune(folder, keep_count())
    return final


def drive_keep() -> int:
    try:
        return max(7, min(int(os.environ.get("OISHA_DB_BACKUP_DRIVE_KEEP", "30")), 365))
    except ValueError:
        return 30


def drive_enabled() -> bool:
    return os.environ.get("OISHA_DB_BACKUP_DRIVE", "1").strip() != "0"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _same(meta: dict, sha256: str, size: int) -> bool:
    """Drive javobi serverdagi fayl bilan bir xilmi (SHA-256, boʻlmasa hajm)."""
    if meta.get("sha256Checksum"):
        return meta["sha256Checksum"] == sha256
    return str(meta.get("size", "")) == str(size)


def _q(value: str) -> str:
    return value.replace("\\", "\\\\").replace("'", "\\'")


def _list(service, query: str) -> list[dict]:
    files, token = [], None
    while True:
        resp = service.files().list(
            q=query, fields="nextPageToken, files(id, name, size, sha256Checksum)",
            pageSize=200, pageToken=token,
            supportsAllDrives=True, includeItemsFromAllDrives=True,
        ).execute()
        files.extend(resp.get("files", []))
        token = resp.get("nextPageToken")
        if not token:
            return files


def drive_folder(service, root: str) -> str:
    found = _list(service, f"'{_q(root)}' in parents and name = '{DRIVE_FOLDER_NAME}' "
                           f"and mimeType = '{FOLDER_MIME}' and trashed = false")
    if found:
        return found[0]["id"]
    made = service.files().create(
        body={"name": DRIVE_FOLDER_NAME, "mimeType": FOLDER_MIME, "parents": [root]},
        fields="id", supportsAllDrives=True,
    ).execute()
    return made["id"]


def drive_upload(service, path: Path, root: str, keep: int | None = None) -> str:
    """Nusxani Drive papkasiga yuklaydi, SHA-256 ni tekshiradi, eskilarini savatga oladi."""
    from googleapiclient.http import MediaFileUpload

    prefix, suffix = next(kind for kind in COPY_KINDS if path.name.startswith(kind[0]))
    folder = drive_folder(service, root)
    local_sum, local_size = _sha256(path), path.stat().st_size
    same = _list(service, f"'{folder}' in parents and name = '{_q(path.name)}' and trashed = false")
    match = next((f for f in same if _same(f, local_sum, local_size)), None)
    if match:
        file_id = match["id"]
    else:
        made = service.files().create(
            body={"name": path.name, "parents": [folder]},
            media_body=MediaFileUpload(str(path), mimetype="application/octet-stream", resumable=True),
            fields="id, size, sha256Checksum", supportsAllDrives=True,
        ).execute()
        if not made.get("sha256Checksum"):
            made = service.files().get(fileId=made["id"], fields="id, size, sha256Checksum",
                                       supportsAllDrives=True).execute()
        if not _same(made, local_sum, local_size):
            raise RuntimeError("Driveʼga yuklangan nusxa serverdagisiga mos kelmadi")
        file_id = made["id"]
        for old in same:
            service.files().update(fileId=old["id"], body={"trashed": True},
                                   supportsAllDrives=True).execute()
    copies = sorted(
        (f for f in _list(service, f"'{folder}' in parents and trashed = false")
         if f["name"].startswith(prefix) and f["name"].endswith(suffix)),
        key=lambda f: f["name"], reverse=True,
    )
    for old in copies[keep or drive_keep():]:
        service.files().update(fileId=old["id"], body={"trashed": True},
                               supportsAllDrives=True).execute()
    return file_id


def drive_service():
    from src.services.core.gdrive import GoogleDriveSync

    return GoogleDriveSync(os.environ.get("GSHEET_CREDS_FILE", "service_account.json")).service


def send_to_drive(path: Path, service_fn=None) -> None:
    root = os.environ.get("GDRIVE_OFFLOAD_FOLDER_ID", "").strip()
    if not drive_enabled():
        return
    if not root:
        raise RuntimeError("Drive papkasi sozlanmagan")
    drive_upload((service_fn or drive_service)(), path, root)


def _send(text: str) -> None:
    token = os.environ.get("BOT_TOKEN")
    chat = os.environ.get("CRM_MIRROR_REPORT_CHAT_ID") or os.environ.get("OWNER_ID")
    if not token or not chat:
        return
    try:
        requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                      json={"chat_id": chat, "text": text}, timeout=30)
    except requests.RequestException:
        pass


def notify_failure(reason: str) -> None:
    _send("⚠️ Oisha bazasining kechagi zaxira nusxasi olinmadi\n"
          f"Sabab: {reason}\n"
          "Baza oʻzi ishlayapti, faqat bugungi nusxa yoʻq. Ertaga yana urinadi.")


def notify_drive_failure(reason: str) -> None:
    _send("⚠️ Kechagi baza nusxasi Google Driveʼga yuklanmadi\n"
          f"Sabab: {reason}\n"
          "Serverdagi nusxa joyida. Ertaga yana urinadi.")


def notify_config_failure(reason: str) -> None:
    _send("⚠️ Server sozlamalari yoki maxfiy papkaning shifrlangan nusxasi Google Driveʼga yuklanmadi\n"
          f"Sabab: {reason}\n"
          "Server ishlayapti, oldingi nusxalar joyida. Ertaga yana urinadi.")


def backup_config() -> bool:
    if not drive_enabled():
        return True
    try:
        from scripts import config_backup

        name = config_backup.send_all(send_to_drive)
    except Exception as exc:  # noqa: BLE001 - one plain alert for any failure
        reason = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
        print(f"Config backup failed: {reason}", file=sys.stderr)
        notify_config_failure(reason)
        return False
    print(f"Config backup ok: {name}")
    return True


def backup_database() -> bool:
    try:
        path = run()
    except Exception as exc:  # noqa: BLE001 - one plain alert for any failure
        reason = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
        print(f"DB backup failed: {reason}", file=sys.stderr)
        notify_failure(reason)
        return False
    print(f"DB backup ok: {path.name} ({path.stat().st_size} bytes)")
    try:
        send_to_drive(path)
    except Exception as exc:  # noqa: BLE001 - one plain alert for any failure
        reason = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
        print(f"DB backup Drive upload failed: {reason}", file=sys.stderr)
        notify_drive_failure(reason)
        return False
    return True


def main() -> int:
    database_ok = backup_database()
    config_ok = backup_config()
    return 0 if database_ok and config_ok else 1


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    raise SystemExit(main())
