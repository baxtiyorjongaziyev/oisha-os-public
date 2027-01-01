"""Offline restore into a new directory, with signature verification first."""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

from scripts import backup_archive, backup_auth


def _write_new(destination: Path, files: dict[str, bytes], directories: set[str]) -> None:
    # The caller never supplies a live credential directory. Refuse existing targets.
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
    with source.open("rb") as handle:
        envelope = handle.read(backup_auth.MAX_ENVELOPE + 1)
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
            ["openssl", "cms", "-decrypt", "-binary", "-inform", "DER", "-inkey", str(args.decrypt_key)],
            input=ciphertext, capture_output=True, timeout=60, check=False,
        )
        if result.returncode:
            raise ValueError("CMS decryption failed")
        return result.stdout

    try:
        restore(args.input, args.verify_key.read_bytes(), decrypt, args.output)
    except Exception:  # noqa: BLE001 - never print credentials, key paths or OpenSSL stderr
        print("Backup restore failed; no live files were changed.", file=sys.stderr)
        return 1
    print("Verified backup restored into the new isolated directory.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
