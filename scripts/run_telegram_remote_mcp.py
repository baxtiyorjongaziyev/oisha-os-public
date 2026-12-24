"""claude.ai Telegram connector (OAuth, owner-approved writes). See
``src/services/core/telegram_mcp/remote.py`` and ``docs/claude-telegram-mcp.md``.

``--revoke-all`` cancels every access claude.ai was given.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import uvicorn  # noqa: E402


def _oauth():
    from src.services.core.amocrm_mcp.oauth import OwnerApprovedOAuth, portable_callbacks, codex_loopback_ports
    from src.services.core.telegram_mcp.remote import CONSENT, SCOPE

    portable = os.getenv("TELEGRAM_MCP_PORTABLE_WORK_GROUPS") == "1"
    ports = codex_loopback_ports(os.getenv("TELEGRAM_MCP_CODEX_LOOPBACK_PORTS", "")) if portable else frozenset()
    os.umask(0o077)
    return OwnerApprovedOAuth(
        os.getenv("TELEGRAM_REMOTE_MCP_OAUTH_DB", "data/telegram_mcp_oauth.sqlite"),
        os.getenv("TELEGRAM_REMOTE_MCP_PUBLIC_URL", "https://oisha.jonbranding.uz/telegram"),
        scope=SCOPE, service="Telegram",
        consent=("Faqat ruxsat berilgan ish guruhlari. Har bir yozish amali alohida tasdiqlanadi."
                 if portable else CONSENT),
        callbacks=(portable_callbacks(os.getenv("TELEGRAM_MCP_CALLBACKS", ""), allow_empty=bool(ports))
                   if portable else None),
        loopback_ports=ports,
    )


def _secret(value: object) -> str:
    getter = getattr(value, "get_secret_value", None)
    return str(getter() if callable(getter) else value or "").strip()


def main() -> None:
    if "--revoke-all" in sys.argv:
        from src.services.core.amocrm_mcp.oauth import revoke_all_grants

        db = os.getenv("TELEGRAM_REMOTE_MCP_OAUTH_DB", "data/telegram_mcp_oauth.sqlite")
        print(f"revoked {revoke_all_grants(db)} entries")
        return
    from src.services.core.telegram_mcp.approval_ui import TelegramApprovalNotifier
    from src.services.core.telegram_mcp.gateway import GatewayService
    from src.services.core.telegram_mcp.remote import RemoteTelegram, build_app, portable_groups
    from src.services.core.telegram_mcp.store import ApprovalStore
    from src.services.core.telegram_mcp.upstream import UpstreamClient
    from src.settings import settings

    host = os.getenv("TELEGRAM_REMOTE_MCP_HOST", "127.0.0.1")
    port = int(os.getenv("TELEGRAM_REMOTE_MCP_PORT", "8798"))
    if host not in {"127.0.0.1", "localhost"}:
        raise RuntimeError("Telegram remote MCP must bind to loopback (nginx terminates TLS)")
    service = GatewayService(
        UpstreamClient(settings.TELEGRAM_MCP_UPSTREAM_URL),
        ApprovalStore("data/telegram_mcp_approvals.db"),
        TelegramApprovalNotifier(_secret(settings.BOT_TOKEN), settings.OWNER_ID),
        approval_ttl_seconds=settings.TELEGRAM_MCP_APPROVAL_TTL_SECONDS,
    )
    groups = (portable_groups(os.getenv("TELEGRAM_MCP_WORK_GROUP_IDS", ""))
              if os.getenv("TELEGRAM_MCP_PORTABLE_WORK_GROUPS") == "1" else None)
    uvicorn.run(build_app(RemoteTelegram(service, groups), _oauth()), host=host, port=port,
                log_level="info", access_log=False, proxy_headers=True)


if __name__ == "__main__":
    main()
