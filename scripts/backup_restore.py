"""Offline restore into a new directory, with signature verification first."""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

from scripts import backup_archive, backup_auth


def _workspace_path(path: Path, *, existing: bool) -> Path:
    """Confine all CLI I/O to the explicitly selected offline working directory."""
    root = Path.cwd().resolve(strict=True)
    if ".." in path.parts:
        raise ValueError("parent traversal is not allowed")
    absolute = path.absolute()
    resolved = absolute.resolve(strict=existing)
    if resolved == root or not resolved.is_relative_to(root):
        raise ValueError("restore paths must stay in the offline working directory")
    # Reject symlink ancestors even if their resolved target is inside the workspace.
    with backup_archive._root(absolute.parent):
        pass
    if absolute.is_symlink():
        raise ValueError("restore inputs must not be symlinks")
    return resolved


def _read_workspace(path: Path, limit: int) -> bytes:
    path = _workspace_path(path, existing=True)
    with backup_archive._root(path.parent) as parent:
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    with os.fdopen(fd, "rb") as handle:
        import stat

        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise ValueError("restore input must be a regular file")
        data = handle.read(limit + 1)
    if len(data) > limit:
        raise ValueError("restore input is too large")
    return data


def _write_new(destination: Path, files: dict[str, bytes], directories: set[str]) -> None:
    destination = _workspace_path(destination, existing=False)
    # Refuse existing targets, including any existing credential directory.
    with backup_archive._root(destination.parent) as parent:
        os.mkdir(destination.name, mode=0o700, dir_fd=parent)
    with backup_archive._root(destination) as root:
        for name in sorted(directories | set(files)):
            parts = name.split("/")
            fd = os.dup(root)
            try:
                for part in parts[:-1] if name in files else parts:
                    try:
                        os.mkdir(part, mode=0o700, dir_fd=fd)
                    except FileExistsError:
                        pass
                    child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                    os.close(fd)
                    fd = child
                if name in files:
                    child = os.open(parts[-1], os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
                    with os.fdopen(child, "wb") as handle:
                        handle.write(files[name])
            finally:
                os.close(fd)


def restore(source: Path, trusted_public_pem: bytes, decrypt, destination: Path) -> None:
    """Authenticate before invoking decryption or inspecting any plaintext."""
    source = _workspace_path(source, existing=True)
    destination = _workspace_path(destination, existing=False)
    if not backup_auth.NAME.fullmatch(source.name):
        raise ValueError("invalid backup input name")
    envelope = _read_workspace(source, backup_auth.MAX_ENVELOPE)
    ciphertext = backup_auth.verify(envelope, trusted_public_pem, source.name)
    plain = decrypt(ciphertext)
    if source.name.startswith("oisha-private-"):
        files, directories = backup_archive.unpack(plain)
    else:
        if not plain.strip() or len(plain) > backup_archive.MAX_BYTES:
            raise ValueError("empty or oversized settings backup")
        files, directories = {"settings.env": plain}, set()
    _write_new(destination, files, directories)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--verify-key", type=Path, required=True, help="public key pinned outside Drive")
    parser.add_argument("--decrypt-key", type=Path, required=True, help="owner-only recipient key, offline computer only")
    parser.add_argument("--output", type=Path, required=True, help="new isolated directory")
    args = parser.parse_args(argv)

    def decrypt(ciphertext):
        result = subprocess.run(
            ["openssl", "cms", "-decrypt", "-binary", "-inform", "DER", "-inkey", str(decrypt_key)],
            input=ciphertext, capture_output=True, timeout=60, check=False,
        )
        if result.returncode:
            raise ValueError("CMS decryption failed")
        return result.stdout

    try:
        # Validate all paths before opening the public key or invoking OpenSSL.
        source = _workspace_path(args.input, existing=True)
        output = _workspace_path(args.output, existing=False)
        decrypt_key = _workspace_path(args.decrypt_key, existing=True)
        verify_key = _read_workspace(args.verify_key, 65536)
        restore(source, verify_key, decrypt, output)
    except Exception:  # noqa: BLE001 - never print credentials, key paths or OpenSSL stderr
        print("Backup restore failed; no live files were changed.", file=sys.stderr)
        return 1
    print("Verified backup restored into the new isolated directory.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
