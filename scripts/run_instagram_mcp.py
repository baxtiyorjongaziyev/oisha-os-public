"""claude.ai connector for the owner's Instagram (read only). See ``src/services/core/instagram_mcp``.

``--revoke-all`` cancels every access claude.ai was given.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import uvicorn  # noqa: E402


def _oauth():
    from src.services.core.amocrm_mcp.oauth import OwnerApprovedOAuth
    from src.services.core.instagram_mcp.server import CONSENT, SCOPE

    os.umask(0o077)
    return OwnerApprovedOAuth(
        os.getenv("INSTAGRAM_MCP_OAUTH_DB", "data/instagram_mcp_oauth.sqlite"),
        os.getenv("INSTAGRAM_MCP_PUBLIC_URL", "https://oisha.jonbranding.uz/instagram"),
        scope=SCOPE, service="Instagram", consent=CONSENT,
    )


def main() -> None:
    if "--revoke-all" in sys.argv:
        print(f"revoked {_oauth().revoke_all()} entries")
        return
    from src.services.core.instagram_mcp.reader import InstagramReader
    from src.services.core.instagram_mcp.server import build_app

    host = os.getenv("INSTAGRAM_MCP_HOST", "127.0.0.1")
    if host not in {"127.0.0.1", "localhost"}:
        raise RuntimeError("Instagram MCP must bind to loopback (nginx terminates TLS)")
    uvicorn.run(build_app(InstagramReader(), _oauth()), host=host, port=int(os.getenv("INSTAGRAM_MCP_PORT", "8795")),
                log_level="info", access_log=False, proxy_headers=True)


if __name__ == "__main__":
    main()
