"""claude.ai connector for the owner's second brain (Obsidian vault) on the server.
See ``src/services/core/brain_mcp`` and ``docs/claude-brain-mcp.md``.

``--revoke-all`` cancels every access claude.ai was given.
``--sync-once`` clones or pulls the vault once and prints the result (no server).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import uvicorn


def _oauth():
    from src.services.core.amocrm_mcp.oauth import OwnerApprovedOAuth
    from src.services.core.brain_mcp.server import CONSENT, SCOPE

    os.umask(0o077)
    return OwnerApprovedOAuth(
        os.getenv("BRAIN_MCP_OAUTH_DB", "data/brain_mcp_oauth.sqlite"),
        os.getenv("BRAIN_MCP_PUBLIC_URL", "https://oisha.jonbranding.uz/brain"),
        scope=SCOPE, service="Second Brain", consent=CONSENT,
    )


def _vault():
    from src.services.core.brain_mcp.vault import BrainVault, GitSync

    root = Path(os.getenv("BRAIN_VAULT_DIR", "data/brain-vault")).resolve()
    key = os.getenv("BRAIN_VAULT_SSH_KEY", "data/brain_vault_key")
    git = GitSync(
        root=root,
        remote=os.getenv("BRAIN_VAULT_REMOTE", "git@github.com:baxtiyorjongaziyev/second-brain.git"),
        branch=os.getenv("BRAIN_VAULT_BRANCH", "master"),
        ssh_key=Path(key).resolve() if key else None,
        known_hosts=Path(os.getenv("BRAIN_VAULT_KNOWN_HOSTS", "data/brain_known_hosts")).resolve(),
    )
    return BrainVault(root, git, agent=os.getenv("BRAIN_AGENT", "claude-ai"))


def main() -> None:
    if "--revoke-all" in sys.argv:
        print(f"revoked {_oauth().revoke_all()} entries")
        return
    vault = _vault()
    if "--sync-once" in sys.argv:
        ok = vault.git.sync()
        print("brain vault: synced" if ok else f"brain vault: not ready ({vault.git.last_error or '?'})")
        return
    from src.services.core.brain_mcp.server import build_app

    host = os.getenv("BRAIN_MCP_HOST", "127.0.0.1")
    port = int(os.getenv("BRAIN_MCP_PORT", "8796"))
    if host not in {"127.0.0.1", "localhost"}:
        raise RuntimeError("Brain MCP must bind to loopback (nginx terminates TLS)")
    every = max(30, int(os.getenv("BRAIN_SYNC_SECONDS", "120")))
    uvicorn.run(build_app(vault, _oauth(), sync_every=every), host=host, port=port,
                log_level="info", access_log=False, proxy_headers=True)


if __name__ == "__main__":
    main()
