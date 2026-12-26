from __future__ import annotations

import os


def main() -> None:
    dedicated = (os.getenv("TELEGRAM_MCP_SESSION_STRING") or "").strip()
    production = (os.getenv("USERBOT_SESSION_STRING") or "").strip()
    if not dedicated:
        raise RuntimeError("TELEGRAM_MCP_SESSION_STRING is required")
    if production and dedicated == production:
        raise RuntimeError("Telegram MCP must not reuse USERBOT_SESSION_STRING")
    os.environ["TELEGRAM_SESSION_STRING"] = dedicated
    os.environ.setdefault("TELEGRAM_API_ID", os.getenv("API_ID", ""))
    os.environ.setdefault("TELEGRAM_API_HASH", os.getenv("API_HASH", ""))
    os.environ.setdefault("TELEGRAM_EXPOSED_TOOLS", "all")
    os.environ["MCP_TRANSPORT"] = "http"
    os.environ["MCP_HOST"] = "127.0.0.1"
    os.environ["MCP_PORT"] = "8765"

    from telegram_mcp.runner import main as telegram_mcp_main

    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from src.services.core.telegram_mcp import astra_review, attachments, name_photo

    astra_review.register()
    try:
        name_photo.register()
    except Exception as exc:  # qoʻshimcha vosita ulagichning oʻzini toʻxtatib qoʻymasin
        print(f"tekshiruv_photo oʻchiq: {type(exc).__name__}", file=sys.stderr)
    try:
        print(f"media vositalari: {len(attachments.register())} ta", file=sys.stderr)
    except Exception as exc:
        print(f"media vositalari oʻchiq: {type(exc).__name__}: {exc}", file=sys.stderr)
    telegram_mcp_main()


if __name__ == "__main__":
    main()
