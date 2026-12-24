from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import uvicorn  # noqa: E402

from src.services.core.amocrm_mcp.server import build_app  # noqa: E402


def _mode() -> tuple[bool, bool]:
    read_only = os.getenv("AMOCRM_MCP_PORTABLE_READ_ONLY") == "1"
    return read_only or os.getenv("AMOCRM_MCP_PORTABLE_APPROVALS") == "1", read_only


def _oauth(secret: str):
    portable, read_only = _mode()
    if os.getenv("AMOCRM_MCP_OAUTH", "1") == "0":
        if portable:
            raise RuntimeError("Portable amoCRM MCP requires OAuth")
        return None
    from src.services.core.amocrm_mcp.oauth import OwnerApprovedOAuth, portable_callbacks, codex_loopback_ports

    ports = codex_loopback_ports(os.getenv("AMOCRM_MCP_CODEX_LOOPBACK_PORTS", "")) if portable else frozenset()
    os.umask(0o077)
    return OwnerApprovedOAuth(
        os.getenv("AMOCRM_MCP_OAUTH_DB", "data/amocrm_mcp_oauth.sqlite"),
        os.getenv("AMOCRM_MCP_PUBLIC_URL", "https://oisha.jonbranding.uz/amocrm"),
        static_secret="" if portable else secret,
        callbacks=(portable_callbacks(os.getenv("AMOCRM_MCP_CALLBACKS", ""), allow_empty=bool(ports))
                   if portable else None),
        loopback_ports=ports,
        **({"consent": ("Ulagich amoCRM maʼlumotlarini faqat oʻqiydi." if read_only
                          else "Har bir amoCRM oʻzgarishi uchun alohida tasdiq soʻraladi.")}
           if portable else {}),
    )


def main() -> None:
    if "--revoke-all" in sys.argv:
        from src.services.core.amocrm_mcp.oauth import revoke_all_grants

        db = os.getenv("AMOCRM_MCP_OAUTH_DB", "data/amocrm_mcp_oauth.sqlite")
        print(f"revoked {revoke_all_grants(db)} entries")
        return
    host = os.getenv("AMOCRM_MCP_HOST", "127.0.0.1")
    port = int(os.getenv("AMOCRM_MCP_PORT", "8799"))
    if host not in {"127.0.0.1", "localhost"}:
        raise RuntimeError("amoCRM MCP must bind to loopback (nginx terminates TLS)")
    secret = os.getenv("AMOCRM_MCP_TOKEN", "").strip()
    portable, read_only = _mode()
    if portable:
        secret = ""
    uvicorn.run(build_app(secret, oauth=_oauth(secret), read_only=read_only, portable=portable), host=host, port=port, log_level="info",
                access_log=False, proxy_headers=True)


if __name__ == "__main__":
    main()
