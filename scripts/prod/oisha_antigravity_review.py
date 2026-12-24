"""One daily engineering review. Run only as the dedicated oisha-agy user."""

import http.client
import json
import os
import re
import stat
import subprocess
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile

AGY = "/opt/oisha-agy/bin/agy"
HOME = Path("/var/lib/oisha-agy")
ATTESTATION = Path("/etc/oisha-subscriptions/agy-personal")
ENV = {"HOME": str(HOME), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "NO_COLOR": "1"}
TASHKENT = timezone(timedelta(hours=5))
SETTINGS = {
    "useG1Credits": False,
    "modelProvider": "",
    "agentMode": "",
    "toolPermission": "strict",
    "allowNonWorkspaceAccess": False,
    "permissions": {
        "deny": [
            "read_file(*)", "write_file(*)", "command(*)",
            "read_url(*)", "execute_url(*)", "mcp(*)",
        ]
    },
}


def readiness() -> dict[str, bool]:
    """Never forward health details, follow redirects or use an HTTP proxy."""
    try:
        with closing(http.client.HTTPConnection("127.0.0.1", 8080, timeout=5)) as conn:
            conn.request("GET", "/readyz/")
            response = conn.getresponse()
            if response.status not in (200, 503):
                return {}
            body = json.loads(response.read(32768))
    except (OSError, http.client.HTTPException, ValueError, RecursionError):
        return {}
    if not isinstance(body, dict) or not isinstance(body.get("degraded"), list):
        return {}
    if body.get("ready") is not (response.status == 200):
        return {}
    return {"ready": body["ready"], "degraded": bool(body["degraded"])}


def personal_login() -> bool:
    # Status is the only auth probe. Do not open credentials or log identifiers.
    result = subprocess.run(
        [AGY, "login", "--status"],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        timeout=15, env=ENV, check=False,
    )
    if result.returncode:
        return False
    status = result.stdout.decode("utf-8", "replace").lower()
    if re.search(r"workspace|cloud|enterprise|business|team|pay.as.you.go|api.key|byok|gcp", status):
        return False
    if re.search(r"\b(google ai (pro|ultra)|personal plan)\b", status):
        return True
    # A CLI version that only reports the account needs an owner-confirmed plan.
    try:
        meta = ATTESTATION.lstat()
        return (
            stat.S_ISREG(meta.st_mode) and meta.st_uid == 0 and not meta.st_mode & 0o022
            and meta.st_size <= 16 and ATTESTATION.read_bytes().strip() == b"personal"
        )
    except OSError:
        return False


def assess(metrics: dict[str, bool]) -> str | None:
    prompt = (
        "Perform a daily engineering review of this single Oisha readiness sample. "
        "ready means the service can serve requests. degraded means at least one "
        "non-blocking dependency has an issue. Report the observations and one "
        "safe next diagnostic check in Uzbek, in up to 3 sentences. No tools, no "
        "changes, no speculation about causes or past uptime. Input: "
        + json.dumps(metrics)
    )
    result = subprocess.run(
        [
            AGY, "--settings", json.dumps(SETTINGS), "--sandbox",
            "--disable-slash-commands", "--print-timeout", "60s",
            "--output-format", "json", "-p", prompt,
        ],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        timeout=75, env=ENV, check=False,
    )
    if result.returncode or len(result.stdout) > 65536:
        return None
    try:
        payload = json.loads(result.stdout)
    except (ValueError, RecursionError):
        return None
    if not isinstance(payload, dict) or payload.get("status") != "SUCCESS":
        return None
    answer = payload.get("response")
    if not isinstance(answer, str) or not 0 < len(answer.strip()) <= 2000:
        return None
    return answer.strip()


def save(reports: Path, now: datetime, metrics: dict, answer: str) -> None:
    record = {
        "observed_at": now.isoformat(),
        "source": "Oisha /readyz/",
        "metrics": metrics,
        "review": answer,
    }
    path = reports / f"{now.date()}.json"
    with NamedTemporaryFile(mode="w", dir=reports, delete=False, encoding="utf-8") as f:
        json.dump(record, f, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)


def daily_review(reports: Path) -> str:
    today = datetime.now(TASHKENT).date()
    marker = reports / f"{today}.attempt"
    if marker.exists() or (reports / f"{today}.json").exists():
        return "already_attempted"
    if not personal_login():
        return "skip_unverified_login"
    metrics = readiness()
    if not metrics:
        return "skip_readiness_unavailable"
    now = datetime.now(TASHKENT)
    if today != now.date():
        return "skip_date_changed"
    reports.mkdir(mode=0o700, exist_ok=True)
    cutoff = (today - timedelta(days=29)).isoformat()
    for old in reports.iterdir():
        if old.stem < cutoff and re.fullmatch(r"\d{4}-\d{2}-\d{2}\.(attempt|json)", old.name):
            old.unlink(missing_ok=True)
    try:
        # An ambiguous timeout may already have consumed allowance. Never replay it.
        marker.touch(mode=0o600, exist_ok=False)
    except FileExistsError:
        return "already_attempted"
    answer = assess(metrics)
    if answer is None:
        return "review_unavailable"
    save(reports, now, metrics, answer)
    return "saved"


if __name__ == "__main__":
    os.umask(0o077)
    try:
        status = daily_review(HOME / "reports")
    except (OSError, ValueError, RecursionError, subprocess.SubprocessError):
        status = "review_unavailable"
    print(status)
    raise SystemExit(1 if status == "review_unavailable" else 0)

