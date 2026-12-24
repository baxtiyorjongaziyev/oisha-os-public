"""One local ledger for model attempts. Never persist request bodies or credentials."""
import json
import logging
import os
import sqlite3
import time
from contextlib import closing
from datetime import timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

HOSTS = {
    "api.groq.com": "groq", "generativelanguage.googleapis.com": "gemini",
    "openrouter.ai": "openrouter", "api.cerebras.ai": "cerebras",
    "api.cloudflare.com": "cloudflare", "api.anthropic.com": "anthropic",
}


def delay(value, now):
    try:
        seconds = int(value)
    except (ValueError, TypeError):
        try:
            seconds = int(parsedate_to_datetime(value).astimezone(timezone.utc).timestamp() - now)
        except (TypeError, ValueError, OverflowError, AttributeError):
            seconds = 120
    return min(86400, max(5, seconds))


def connect(path):
    db = sqlite3.connect(path, timeout=2)
    db.executescript("""
    CREATE TABLE IF NOT EXISTS pauses (provider TEXT, model TEXT, until REAL, PRIMARY KEY(provider,model));
    CREATE TABLE IF NOT EXISTS attempts (at REAL, role TEXT, task TEXT, provider TEXT, model TEXT,
        status INTEGER, tokens_in INTEGER, tokens_out INTEGER, usd REAL);
    CREATE INDEX IF NOT EXISTS by_time ON attempts(at);
    """)
    return db


def ready(path, provider, model):
    try:
        return _ready(path, provider, model)
    except sqlite3.Error as exc:
        logging.warning("AI cooldown unavailable: %s", type(exc).__name__)
        return True


def _ready(path, provider, model):
    with closing(connect(path)) as db:
        return not db.execute("SELECT 1 FROM pauses WHERE provider=? AND model=? AND until>?",
                              (provider, model, time.time())).fetchone()


def usage(response):
    metadata = getattr(response, "usage_metadata", None)
    if metadata is not None:
        return getattr(metadata, "prompt_token_count", None), getattr(metadata, "candidates_token_count", None), None
    try:
        data = response.json()
        u = data.get("usage") or data.get("usageMetadata") or data.get("result", {}).get("usage") or {}
        return (u.get("prompt_tokens", u.get("promptTokenCount", u.get("input_tokens"))),
                u.get("completion_tokens", u.get("candidatesTokenCount", u.get("output_tokens"))), u.get("cost"))
    except (ValueError, AttributeError, TypeError):
        return None, None, None


def record(path, role, task, provider, model, response, status=None):
    try:
        _record(path, role, task, provider, model, response, status)
    except sqlite3.Error as exc:
        logging.warning("AI usage unavailable: %s", type(exc).__name__)


def _record(path, role, task, provider, model, response, status):
    now = time.time()
    status = status or (response.status_code if response is not None else 599)
    counts = usage(response) if status == 200 else (None,) * 3
    tokens_in, tokens_out, cost = (v if type(v) in (float, int) and v >= 0 else None for v in counts)
    with closing(connect(path)) as db, db:
        db.execute("INSERT INTO attempts VALUES (?,?,?,?,?,?,?,?,?)",
                   (now, role, task, provider, model, status, tokens_in, tokens_out,
                    cost if provider == "openrouter" else None))
        db.execute("DELETE FROM attempts WHERE at<?", (now - 90 * 86400,))
        if status == 429 or status >= 500:
            wait = delay(getattr(response, "headers", {}).get("Retry-After"), now) if status == 429 else 20
            db.execute("INSERT INTO pauses VALUES(?,?,?) ON CONFLICT(provider,model) "
                       "DO UPDATE SET until=max(until,excluded.until)", (provider, model, now + wait))


async def controlled(send, url, *, role="oisha", task="text", model=None, **kwargs):
    import httpx

    path = os.getenv("OISHA_AI_LEDGER")
    provider = HOSTS.get(urlsplit(url).hostname)
    if not path or not provider:
        return await send(url, **kwargs)
    model = model or (kwargs.get("json") or {}).get("model") or url.split("/run/")[-1].split("?")[0]
    if model.startswith("http"):
        model = "audio" if "audio" in url else "default"
    if not ready(path, provider, model):
        return httpx.Response(429, request=httpx.Request("POST", url),
                              json={"error": "quota cooldown"}, headers={"X-Local-Pause": "1"})
    try:
        response = await send(url, **kwargs)
    except httpx.TransportError:
        record(path, role, task, provider, model, None)
        raise
    record(path, role, task, provider, model, response)
    return response


def report(path, days=1, readonly=False):
    source = sqlite3.connect("file:" + path + "?mode=ro", uri=True) if readonly else connect(path)
    with closing(source) as db:
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute("""
        SELECT role,task,provider,model,count(*) AS attempts,sum(status=200) AS ok,
        sum(status=429) AS limited,sum(tokens_in) AS input_tokens,sum(tokens_out) AS output_tokens,
        sum(usd) AS reported_usd,sum(status=200 AND usd IS NULL) AS unpriced,
        sum(status=200 AND (tokens_in IS NULL OR tokens_out IS NULL)) AS unmetered
        FROM attempts WHERE at>=? GROUP BY role,task,provider,model ORDER BY role,task,provider,model
        """, (time.time()-days*86400,))]


if __name__ == "__main__":
    print(json.dumps(report(os.environ["OISHA_AI_LEDGER"]), indent=2))
