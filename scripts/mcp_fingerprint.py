#!/usr/bin/env python3
"""Print one hash for everything an MCP service runs: its entry script, every
repository module it imports (also imports inside functions), and extra files
such as its systemd unit, requirements and .env.

The deploy restarts an MCP service only when this hash changes, so a deploy
that touches other parts of Oisha no longer drops connected Claude clients.
Only the hash is printed; file contents never are. Standard library only.
"""

from __future__ import annotations

import ast
import hashlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKAGES = ("src", "scripts")


def _module_file(name: str) -> Path | None:
    if name.split(".")[0] not in PACKAGES:
        return None
    base = ROOT.joinpath(*name.split("."))
    for path in (base.with_suffix(".py"), base / "__init__.py"):
        if path.is_file():
            return path
    return None


def _package(path: Path) -> list[str]:
    """Package parts that relative imports in ``path`` start from."""
    try:
        parts = list(path.relative_to(ROOT).with_suffix("").parts)
    except ValueError:
        return []
    return parts[:-1] if parts else []


def _imports(path: Path) -> set[str]:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (OSError, SyntaxError, UnicodeDecodeError):
        return set()
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                # "from .x import y" inside src/a/b.py means src.a.x (src.a.x.y).
                pkg = _package(path)
                if node.level - 1 > len(pkg):
                    continue
                base = pkg[:len(pkg) - (node.level - 1)]
                module = ".".join(base + ([node.module] if node.module else []))
            else:
                module = node.module or ""
            if not module:
                continue
            names.add(module)
            names.update(f"{module}.{alias.name}" for alias in node.names)
    return names


def repo_modules(entry: Path) -> list[Path]:
    """Repository files reachable from ``entry`` by import, including the
    ``__init__.py`` of every package on the way."""
    seen: set[Path] = set()
    todo = [entry.resolve()]
    while todo:
        path = todo.pop()
        if path in seen or not path.is_file():
            continue
        seen.add(path)
        for name in _imports(path):
            parts = name.split(".")
            for i in range(1, len(parts) + 1):
                found = _module_file(".".join(parts[:i]))
                if found and found not in seen:
                    todo.append(found)
    return sorted(seen)


def fingerprint(entry: Path, extra: list[Path]) -> str:
    digest = hashlib.sha256()
    for path in [*repo_modules(entry), *sorted(p.resolve() for p in extra)]:
        try:
            rel = path.relative_to(ROOT).as_posix()
        except ValueError:
            rel = path.as_posix()
        digest.update(rel.encode() + b"\0")
        digest.update(path.read_bytes() if path.is_file() else b"<missing>")
        digest.update(b"\0")
    return digest.hexdigest()


def main(argv: list[str]) -> int:
    if not argv:
        print("usage: mcp_fingerprint.py ENTRY_SCRIPT [EXTRA_FILE ...]", file=sys.stderr)
        return 2
    print(fingerprint(Path(argv[0]), [Path(p) for p in argv[1:]]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
