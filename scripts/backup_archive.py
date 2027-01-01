"""Bounded, link-free private snapshots and strict in-memory archive validation."""
from __future__ import annotations

import gzip
import io
import os
import stat
import tarfile
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

MAX_FILES = 2048
MAX_BYTES = 64 * 1024 * 1024
MAX_TAR_BYTES = MAX_BYTES + MAX_FILES * 4096 + 10240


def _fingerprint(meta):
    return (meta.st_dev, meta.st_ino, meta.st_mode, meta.st_size, meta.st_mtime_ns, meta.st_ctime_ns, meta.st_nlink)


@contextmanager
def _root(path: Path):
    """Open every ancestor without following symlinks, including the root itself."""
    absolute = path.absolute()
    if ".." in absolute.parts:
        raise RuntimeError("private source path is unsafe")
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for component in absolute.parts[1:]:
            child = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _scan(fd, prefix="", result=None):
    if result is None:
        result = {"": _fingerprint(os.fstat(fd))}
    for name in sorted(os.listdir(fd)):
        relative = f"{prefix}/{name}" if prefix else name
        # The deployed layout includes only the private subtree and root conf/env files.
        if not prefix and name != "oisha-private" and not name.endswith((".conf", ".env")):
            continue
        if "\\" in relative or ":" in relative or len(relative.encode("utf-8")) > 512 or len(relative.split("/")) > 16:
            raise RuntimeError("private source path exceeds archive constraints")
        meta = os.stat(name, dir_fd=fd, follow_symlinks=False)
        if stat.S_ISDIR(meta.st_mode):
            if not prefix and name != "oisha-private":
                raise RuntimeError("credential entry is not a regular file")
            child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            try:
                if _fingerprint(os.fstat(child)) != _fingerprint(meta):
                    raise RuntimeError("private folder changed during snapshot")
                result[relative] = _fingerprint(meta)
                _scan(child, relative, result)
            finally:
                os.close(child)
        elif stat.S_ISREG(meta.st_mode) and meta.st_nlink == 1:
            if not prefix and name == "oisha-private":
                raise RuntimeError("private subtree is not a directory")
            result[relative] = _fingerprint(meta)
        else:
            raise RuntimeError("private source contains a link or special file")
        if len(result) - 1 > MAX_FILES:
            raise RuntimeError("private snapshot has too many entries")
    return result


def _read(fd, name: str, expected: dict) -> bytes:
    parent = os.dup(fd)
    try:
        parts = name.split("/")
        for index, component in enumerate(parts[:-1]):
            child = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            os.close(parent)
            parent = child
            if _fingerprint(os.fstat(parent)) != expected["/".join(parts[:index + 1])]:
                raise RuntimeError("private folder changed during snapshot")
        child = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(child, "rb") as handle:
            if _fingerprint(os.fstat(handle.fileno())) != expected[name]:
                raise RuntimeError("private file changed during snapshot")
            content = handle.read(MAX_BYTES + 1)
            if _fingerprint(os.fstat(handle.fileno())) != expected[name] or len(content) != expected[name][3]:
                raise RuntimeError("private file changed during snapshot")
            return content
    finally:
        os.close(parent)


def build(source: Path) -> bytes:
    """Caller must hold the shared writer lock throughout this snapshot."""
    try:
        with _root(source) as fd:
            before = _scan(fd)
            data, total = {}, 0
            for name, meta in before.items():
                if name and stat.S_ISREG(meta[2]):
                    total += meta[3]
                    if total > MAX_BYTES:
                        raise RuntimeError("private snapshot is too large")
                    data[name] = _read(fd, name, before)
            with _root(source) as current:
                if before != _scan(current):
                    raise RuntimeError("private folder changed during snapshot")
    except OSError as exc:
        raise RuntimeError("maxfiy papka topilmadi yoki xavfsiz nusxalab boʻlmadi") from exc
    if not data:
        raise RuntimeError("maxfiy papka topilmadi yoki boʻsh")
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz", format=tarfile.PAX_FORMAT) as archive:
        for name, meta in sorted(before.items()):
            if not name:
                continue
            member = tarfile.TarInfo(name)
            member.mode = 0o700 if stat.S_ISDIR(meta[2]) else 0o600
            if stat.S_ISDIR(meta[2]):
                member.type = tarfile.DIRTYPE
                archive.addfile(member)
            else:
                member.size = len(data[name])
                archive.addfile(member, io.BytesIO(data[name]))
    packed = buffer.getvalue()
    restored, _ = unpack(packed)
    if restored != data:
        raise RuntimeError("private archive failed its in-memory restore check")
    return packed


def unpack(data: bytes) -> tuple[dict[str, bytes], set[str]]:
    """Validate all paths/types/limits before the restore tool writes any file."""
    with gzip.GzipFile(fileobj=io.BytesIO(data)) as compressed:
        plain = compressed.read(MAX_TAR_BYTES + 1)
    if len(plain) > MAX_TAR_BYTES:
        raise ValueError("private archive is too large")
    files, directories, seen, total = {}, set(), set(), 0
    with tarfile.open(fileobj=io.BytesIO(plain), mode="r:") as archive:
        for member in archive:
            name = member.name
            parts = PurePosixPath(name).parts
            if (not parts or name != "/".join(parts) or name.startswith("/") or ".." in parts
                    or "\\" in name or ":" in name or "\x00" in name):
                raise ValueError("unsafe private archive path")
            if not (parts[0] == "oisha-private" or len(parts) == 1 and name.endswith((".conf", ".env"))):
                raise ValueError("unexpected private archive path")
            if name == "oisha-private" and not member.isdir():
                raise ValueError("private subtree is not a directory")
            if name in seen or len(seen) >= MAX_FILES or not (member.isfile() or member.isdir()):
                raise ValueError("duplicate, linked, special or oversized private archive")
            seen.add(name)
            if member.isdir():
                directories.add(name)
            else:
                total += member.size
                if member.size < 0 or total > MAX_BYTES:
                    raise ValueError("private archive is too large")
                files[name] = archive.extractfile(member).read()
                if len(files[name]) != member.size:
                    raise ValueError("truncated private archive")
    if not files:
        raise ValueError("private archive contains no files")
    for name in seen:
        if any(str(parent) in files for parent in PurePosixPath(name).parents):
            raise ValueError("private archive file and directory conflict")
    return files, directories
