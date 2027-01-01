"""Host-local locks shared by backup invocations and cooperating secret writers."""
from __future__ import annotations

import os
import stat
from contextlib import contextmanager
from pathlib import Path


def directory() -> Path:
    return Path(os.environ.get("OISHA_DB_BACKUP_DIR", "/home/deploy/oisha-backups/db"))


@contextmanager
def locked(name: str, *, shared: bool = False):
    import fcntl

    folder = directory()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    from scripts.backup_archive import _root

    with _root(folder) as parent:
        folder_meta = os.fstat(parent)
        if folder_meta.st_uid != os.getuid() or folder_meta.st_mode & 0o077:
            raise RuntimeError("backup lock directory is not private")
        fd = os.open(name, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600, dir_fd=parent)
    try:
        meta = os.fstat(fd)
        if not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1 or meta.st_uid != os.getuid() or meta.st_mode & 0o077:
            raise RuntimeError("backup lock is not private")
        fcntl.flock(fd, fcntl.LOCK_SH if shared else fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)
