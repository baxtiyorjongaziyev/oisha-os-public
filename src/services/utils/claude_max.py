"""Claude obuna tokeni (`CLAUDE_CODE_OAUTH_TOKEN`) orqali matn generatsiyasi (`claude -p`).

Asosiy LLM provayderi sifatida ishlaydi; vositalar, MCP va sessiya yozuvi oʻchirilgan,
bola jarayonga faqat toza muhit va stdin orqali prompt beriladi.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

USAGE_FILE = Path("data/claude_max_usage.json")
_DEFAULT_SYSTEM = "Siz ichki tahlil yordamchisisiz. Faqat soʻralgan natijani qaytaring."
# Server xotirasi kam: butun jarayonda bir vaqtda bitta `claude` ishlaydi.
_lock = asyncio.Lock()


def _token(settings_obj: Any) -> str:
    if not hasattr(settings_obj, "CLAUDE_CODE_OAUTH_TOKEN"):
        return ""
    value = getattr(settings_obj, "CLAUDE_CODE_OAUTH_TOKEN", None)
    if value is None:
        return os.getenv("CLAUDE_CODE_OAUTH_TOKEN", "").strip()
    getter = getattr(value, "get_secret_value", None)
    return str((getter() if callable(getter) else value) or "").strip()


def _find_claude_bin() -> Optional[str]:
    found = shutil.which("claude")
    if found:
        return found
    for candidate in (
        Path.home() / ".local" / "bin" / "claude",
        Path("/home/deploy/.local/bin/claude"),
        Path("/home/deploy/.npm-global/bin/claude"),
        Path("/usr/local/bin/claude"),
    ):
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def _today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def _used_on(day: str) -> Optional[int]:
    """Shu kundagi chaqiruvlar soni; fayl buzilgan boʻlsa None (chaqiruv toʻxtatiladi)."""
    try:
        data = json.loads(USAGE_FILE.read_text(encoding="utf-8"))
        return int(data["count"]) if data["day"] == day else 0
    except FileNotFoundError:
        return 0
    except (OSError, ValueError, KeyError, TypeError) as exc:
        logger.warning("[CLAUDE_MAX] usage file unreadable, provider off: %s", exc)
        return None


def _reserve_call(settings_obj: Any) -> bool:
    """Kunlik chegaradan bitta chaqiruvni band qiladi (atomar yozuv)."""
    day = _today()
    if _limit_reached(settings_obj, day):
        return False
    USAGE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = USAGE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps({"day": day, "count": (_used_on(day) or 0) + 1}), encoding="utf-8")
    os.replace(tmp, USAGE_FILE)
    return True


def _limit_reached(settings_obj: Any, day: str) -> bool:
    used = _used_on(day)
    return used is None or used >= int(getattr(settings_obj, "CLAUDE_MAX_DAILY_LIMIT", 0) or 0)


def is_available(settings_obj: Any) -> bool:
    return bool(
        getattr(settings_obj, "CLAUDE_MAX_ENABLED", False) is True
        and _token(settings_obj)
        and _find_claude_bin()
        and not _limit_reached(settings_obj, _today())
    )


def _child_env(token: str, home: str, claude_bin: str = "") -> dict[str, str]:
    """Toza muhit: botning boshqa sirlari va ANTHROPIC_API_KEY oʻtmaydi (u tokendan ustun)."""
    env = {k: os.environ[k] for k in ("PATH", "LANG", "SYSTEMROOT") if k in os.environ}
    if claude_bin:
        bin_dir = str(Path(claude_bin).parent)
        cur_path = env.get("PATH", "")
        if bin_dir and bin_dir not in cur_path.split(os.pathsep):
            env["PATH"] = f"{bin_dir}{os.pathsep}{cur_path}" if cur_path else bin_dir
    env.update(
        HOME=home,
        CLAUDE_CODE_OAUTH_TOKEN=token,
        CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
        DISABLE_AUTOUPDATER="1",
    )
    return env


async def _run(args: list[str], prompt: str, token: str, timeout: float) -> bytes:
    claude_bin = args[0] if args else ""
    with tempfile.TemporaryDirectory(prefix="claude-max-", ignore_cleanup_errors=True) as home:
        proc = await asyncio.create_subprocess_exec(
            *args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            cwd=home,
            env=_child_env(token, home, claude_bin),
        )
        try:
            stdout, _ = await asyncio.wait_for(proc.communicate(prompt.encode("utf-8")), timeout)
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
    return stdout


def _parse(stdout: bytes) -> dict[str, Any]:
    try:
        data = json.loads(stdout)
    except ValueError as exc:
        raise RuntimeError("claude_max: invalid CLI output") from exc
    if not isinstance(data, dict):
        raise RuntimeError("claude_max: unexpected CLI output")
    if data.get("is_error") or not str(data.get("result") or "").strip():
        detail = str(data.get("result") or data.get("subtype") or "empty")[:200]
        # "quota" soʻzi router pauzasini 15 daqiqaga uzaytiradi.
        kind = "quota" if "limit" in detail.lower() else "error"
        raise RuntimeError(f"claude_max {kind}: {data.get('api_error_status')} {detail}")
    return data


async def generate(
    settings_obj: Any,
    prompt: str,
    system: Optional[str],
    max_tokens: int,
    *,
    timeout_seconds: Optional[float] = None,
) -> dict[str, Any]:
    """Bitta matnli soʻrov. Vositalar, MCP, sozlama va sessiya yozuvi oʻchirilgan."""
    model = str(getattr(settings_obj, "CLAUDE_MAX_MODEL", "") or "sonnet")
    token_budget = int(max_tokens)
    timeout = float(timeout_seconds or getattr(settings_obj, "CLAUDE_MAX_TIMEOUT_SECONDS", 180) or 180)
    async with _lock:
        if not _reserve_call(settings_obj):
            raise RuntimeError("claude_max quota: daily limit reached")
        args = [
            _find_claude_bin() or "claude", "-p",
            "--model", model,
            "--output-format", "json",
            "--tools", "",
            "--strict-mcp-config",
            "--safe-mode",
            "--no-session-persistence",
            # CLI da chiqish chegarasi yoʻq, shuning uchun koʻrsatma sifatida beriladi.
            "--system-prompt",
            f"{system or _DEFAULT_SYSTEM}\nJavob {token_budget} tokendan oshmasin.",
        ]
        data = _parse(await _run(args, prompt, _token(settings_obj), timeout))
    usage = data.get("usage") or {}
    return {
        "text": data["result"],
        "model": model,
        "tokens_in": sum(
            int(usage.get(k) or 0)
            for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
        ),
        "tokens_out": int(usage.get("output_tokens") or 0),
        "finish_reason": str(data.get("stop_reason") or ""),
    }
