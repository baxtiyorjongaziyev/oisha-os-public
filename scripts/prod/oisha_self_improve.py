"""One socket request per process. Accept only fixed Oisha engineering topics."""
import asyncio
import json
import sys
import time
from pathlib import Path

TOPICS = {
    "timeout": "Prevent unbounded I/O waits in Python asyncio background jobs.",
    "quota": "Respect Retry-After and deduplicate retries after HTTP 429 in async workers.",
    "sqlite": "Reduce SQLite writer contention without losing commits or duplicating work.",
    "imports": "Detect missing Python package dependencies before a Linux service starts.",
    "types": "Catch Python input and attribute type mismatches at a module boundary.",
    "exceptions": "Replace silent Python exception handlers with safe, redacted diagnostics.",
}
STATE = Path("/var/lib/oisha-go")
DAILY = 86400


def _provider():
    # Production runs python -I. This directory is managed by root.
    sys.path.insert(0, "/opt/oisha-go")
    import opencode_go

    return opencode_go


async def review(topic: str) -> str | None:
    if topic not in TOPICS:
        return None
    cache = STATE / f"{topic}.json"
    if cache.exists() and 0 <= time.time() - cache.stat().st_mtime < DAILY:
        data = json.loads(cache.read_text(encoding="utf-8"))
        if isinstance(data, str):
            return data
    # At most one attempt every 15 minutes across all topics, including failures.
    stamp = STATE / "last"
    if stamp.exists() and time.time() - stamp.stat().st_mtime < 900:
        return None
    stamp.touch(mode=0o600)
    text = await _provider().generate_technical(
        "Suggest one small change and one regression test for Oisha OS. "
        "Use plain Uzbek under 500 characters. Never claim a verified cause. "
        + TOPICS[topic]
    )
    if not text:
        return None
    result = " ".join(text.split())[:600]
    cache.write_text(json.dumps(result), encoding="utf-8")
    return result


async def main() -> None:
    if sys.argv[1:] == ["--health"]:
        print(await _provider().health())
        return
    request = sys.stdin.buffer.readline(32)
    if request.endswith(b"\n") and request.isascii():
        try:
            answer = await review(request[:-1].decode("ascii"))
        except (OSError, ValueError, RecursionError):
            answer = None
        print(json.dumps(answer))


if __name__ == "__main__":
    asyncio.run(main())
