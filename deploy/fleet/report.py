"""Local-only fleet telemetry. Never persist raw logs, prompts or account identifiers."""
import datetime as dt
import json
import re
import sqlite3
import subprocess
from pathlib import Path

UNITS = {"Amina": "hermes-gateway", "Oisha": "oisha", "Mr.Jon": "openclaw-gateway"}
EVENTS = {
    "rate_limit_lines": r"\b429\b|rate.limit|weekly limit",
    "timeout_lines": r"timed out|timeout error",
    "failed_reply_lines": r"all models failed|streaming failed before delivery",
    "stalled_lines": r"stalled session",
}


def run(*args):
    return subprocess.check_output(args, timeout=20, text=True, errors="replace")  # nosec B603


def counts(lines):
    return {k: sum(bool(re.search(pattern, line, re.I)) for line in lines)
            for k, pattern in EVENTS.items()}


def service(unit, end):
    properties = run("/usr/bin/systemctl", "show", unit, "-p", "ActiveState",
                     "-p", "MemoryCurrent", "-p", "NRestarts")
    status = dict(line.split("=", 1) for line in properties.splitlines())
    logs = run("/usr/bin/journalctl", "--quiet", "--no-pager", "-u", unit, "-o", "cat",
               "--since", f"@{end - 900}", "--until", f"@{end}").splitlines()
    memory = status["MemoryCurrent"]
    return dict(active=status["ActiveState"], restarts=int(status["NRestarts"]),
                memory_mib=round(int(memory) / 1048576) if memory.isdigit() else None,
                lines=len(logs), events=counts(logs) if logs else None)


def pending_calls():
    path = Path("/var/lib/oisha-calls/inbox.sqlite3")
    if not path.is_file():
        return None
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as db:
        return db.execute("SELECT count(*) FROM inbox WHERE state='pending'").fetchone()[0]


def snapshot():
    now = dt.datetime.now(dt.timezone.utc)
    info = {"as_of": now.isoformat(), "window_seconds": 900, "bots": {}}
    for name, unit in UNITS.items():
        try:
            info["bots"][name] = service(unit, int(now.timestamp()))
        except (OSError, subprocess.SubprocessError, ValueError, KeyError):
            info["bots"][name] = None
    try:
        info["pending_calls"] = pending_calls()
    except sqlite3.Error:
        info["pending_calls"] = None
    try:
        from ai_control import report
        path = Path("/var/lib/oisha-ai/usage.sqlite")
        if path.is_file():
            info["usage"] = report(str(path), readonly=True)
    except (ImportError, OSError, sqlite3.Error):
        info["usage"] = None
    return info


if __name__ == "__main__":
    temporary = Path("/run/oisha-fleet/next.json")
    temporary.write_text(json.dumps(snapshot()), encoding="utf-8")
    temporary.replace(temporary.with_name("report.json"))
