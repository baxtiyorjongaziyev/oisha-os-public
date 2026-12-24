"""Second brain connector on the server: read rules, cloud-only writes, git sync
alongside the owner's computer, and Telegram-approved OAuth."""

import asyncio
import base64
import hashlib
import json
import subprocess
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from starlette.testclient import TestClient

from src.services.core.amocrm_mcp.oauth import OwnerApprovedOAuth
from src.services.core.brain_mcp.server import build_app
from src.services.core.brain_mcp.vault import (
    ADDITIONS_DIR,
    CLOUD_DIR,
    CLOUD_LOG,
    CLOUD_PROPOSALS,
    BrainVault,
    GitSync,
    VaultError,
    looks_secret,
)

BASE = "https://oisha.jonbranding.uz/brain"
CALLBACK = "https://claude.ai/api/mcp/auth_callback"
H = {"accept": "application/json, text/event-stream", "content-type": "application/json"}
INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
    "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}
LIST = {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}
NOTES = {
    "10-Projects/Oisha-OS.md": "# Oisha OS\nHetzner serverda ishlaydi. amoCRM sinxroni.\n",
    "90-AI/Context.md": "# Context\nJon Branding asosiy kontekst.\n",
    "90-AI/Activity Log.md": "# Log\n- 2026-12-14 10:00 | codex | deploy | ok\n",
    "90-AI/archive/Old.md": "# Old\nHetzner eski reja.\n",
    ".obsidian/x.md": "hidden Hetzner",
}


def run(coro):
    return asyncio.run(coro)


def _write(root: Path, files: dict) -> None:
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")


@pytest.fixture
def vault(tmp_path):
    root = tmp_path / "vault"
    _write(root, NOTES)
    return BrainVault(root, git=None)


def test_search_skips_archive_hidden_and_logs(vault):
    paths = [h["path"] for h in vault.search("hetzner")]
    assert paths == ["10-Projects/Oisha-OS.md"]
    assert "90-AI/archive/Old.md" in [h["path"] for h in vault.search("hetzner", include_history=True)]
    assert vault.search("codex") == []
    assert vault.search("codex", include_operational=True)[0]["path"] == "90-AI/Activity Log.md"


def test_read_rules(vault):
    assert "amoCRM" in vault.read("10-Projects/Oisha-OS")["content"]
    for bad in ("../etc/passwd", ".obsidian/x.md", "90-AI/archive/Old.md"):
        with pytest.raises(VaultError):
            vault.read(bad)


def test_write_goes_to_cloud_folder_and_never_overwrites(vault):
    out = run(vault.write_new("10-Projects/Yangi reja.md", "Reja matni"))
    assert out["path"] == f"{CLOUD_DIR}/Yangi reja.md"
    assert "Reja matni" in (vault.root / out["path"]).read_text(encoding="utf-8")
    with pytest.raises(VaultError, match="already exists"):
        run(vault.write_new(out["path"], "boshqa"))
    assert (vault.root / "10-Projects/Oisha-OS.md").read_text(encoding="utf-8") == NOTES["10-Projects/Oisha-OS.md"]


def test_append_uses_companion_note_shown_by_read(vault):
    out = run(vault.append("10-Projects/Oisha-OS.md", "Yangi fakt: brain serverga ko'chdi."))
    assert out["written_to"].startswith(ADDITIONS_DIR + "/")
    assert (vault.root / "10-Projects/Oisha-OS.md").read_text(encoding="utf-8") == NOTES["10-Projects/Oisha-OS.md"]
    read = vault.read("10-Projects/Oisha-OS.md")
    assert "brain serverga" in read["cloud_additions"]
    with pytest.raises(VaultError, match="protected"):
        run(vault.append("90-AI/Context.md", "o'zgartir"))
    with pytest.raises(VaultError, match="not found"):
        run(vault.append("10-Projects/Yoq.md", "x"))


def test_secrets_are_refused(vault):
    token = "1234567890:" + "A" * 35
    assert looks_secret(token) and looks_secret("sk-" + "a" * 30)
    assert not looks_secret("Oddiy matn 2026-12-15, narx 1 200 000 so'm")
    with pytest.raises(VaultError, match="secret"):
        run(vault.write_new("x", f"bot token {token}"))


def test_log_and_proposal_and_context(vault):
    run(vault.log("brain test", "hammasi joyida"))
    run(vault.memory_proposal("Asosiy telefon", "Yangi raqam qo'shilsin", "owner aytdi", "90-AI/Context.md"))
    assert "brain test" in (vault.root / CLOUD_LOG).read_text(encoding="utf-8")
    assert "owner tasdigʻi kutilmoqda" in (vault.root / CLOUD_PROPOSALS).read_text(encoding="utf-8")
    ctx = vault.context()
    assert "90-AI/Context.md" in ctx["core_notes"]
    assert any("brain test" in line for line in ctx["recent_activity"])
    assert any("codex" in line for line in ctx["recent_activity"])


# ---- git: server and the owner's computer write at the same time ----------------

def _git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                   env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                        "GIT_COMMITTER_EMAIL": "t@t", "PATH": "/usr/bin:/bin", "HOME": str(cwd)})


@pytest.fixture
def repos(tmp_path):
    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "-q", "--bare", "-b", "master", str(origin))
    pc = tmp_path / "pc"
    _git(tmp_path, "clone", "-q", str(origin), str(pc))
    _write(pc, NOTES)
    _git(pc, "add", "-A")
    _git(pc, "commit", "-q", "-m", "init")
    _git(pc, "push", "-q", "origin", "HEAD:master")
    git = GitSync(root=tmp_path / "server", remote=str(origin), branch="master")
    return origin, pc, git


def test_server_and_computer_writes_do_not_conflict(repos):
    _origin, pc, git = repos
    assert git.sync() and git.ready
    vault = BrainVault(git.root, git)
    # The computer edits the same project note and pushes first.
    with (pc / "10-Projects/Oisha-OS.md").open("a", encoding="utf-8") as fh:
        fh.write("Kompyuterdan qoʻshimcha.\n")
    _git(pc, "commit", "-qam", "pc edit")
    _git(pc, "push", "-q", "origin", "HEAD:master")
    # The server adds to that note and writes a new one; both reach GitHub.
    assert run(vault.append("10-Projects/Oisha-OS.md", "Serverdan fakt."))["pushed"] is True
    assert run(vault.write_new("Yangi", "Bulutdan nota"))["pushed"] is True
    _git(pc, "pull", "-q", "--rebase", "origin", "master")
    assert "Kompyuterdan" in (pc / "10-Projects/Oisha-OS.md").read_text(encoding="utf-8")
    assert (pc / CLOUD_DIR / "Yangi.md").is_file()
    assert any("Serverdan fakt" in p.read_text(encoding="utf-8") for p in (pc / ADDITIONS_DIR).iterdir())
    # The server copy follows the computer's later changes.
    _write(pc, {"20-Areas/SOP.md": "# SOP\n"})
    _git(pc, "add", "-A")
    _git(pc, "commit", "-qm", "sop")
    _git(pc, "push", "-q", "origin", "HEAD:master")
    assert git.sync() and (git.root / "20-Areas/SOP.md").is_file()


def test_not_ready_until_clone_works(tmp_path):
    git = GitSync(root=tmp_path / "server", remote=str(tmp_path / "missing.git"))
    assert git.sync() is False and git.last_error
    vault = BrainVault(git.root, git)
    with pytest.raises(VaultError, match="yuklanmagan"):
        vault.context()


def _pkce():
    verifier = "v" * 64
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return verifier, challenge


def _register(c):
    return c.post("/register", json={"redirect_uris": [CALLBACK], "client_name": "Claude",
                                     "token_endpoint_auth_method": "none",
                                     "grant_types": ["authorization_code", "refresh_token"],
                                     "response_types": ["code"]})


def _approve_key(url):
    return parse_qs(urlsplit(url).query)["a"][0]


# ---- OAuth: same Telegram approval as the other Oisha connectors --------------

def test_oauth_flow_and_tools(tmp_path, vault):
    sent = []
    auth = OwnerApprovedOAuth(str(tmp_path / "o.sqlite"), BASE, scope="brain", service="Second Brain",
                              consent="test", notify=lambda text, button, url: sent.append(url) or True)
    with TestClient(build_app(vault, auth), base_url="https://oisha.jonbranding.uz") as c:
        assert c.get("/healthz").status_code == 200
        r = c.post("/mcp", json=INIT, headers=H)
        assert r.status_code == 401 and "oauth-protected-resource/brain/mcp" in r.headers["www-authenticate"]
        assert c.post("/k/" + "x" * 40 + "/mcp", json=INIT, headers=H).status_code == 401
        client_id = _register(c).json()["client_id"]
        verifier, challenge = _pkce()
        r = c.get("/authorize", params={
            "response_type": "code", "client_id": client_id, "redirect_uri": CALLBACK,
            "code_challenge": challenge, "code_challenge_method": "S256", "state": "s",
            "resource": BASE + "/mcp"}, follow_redirects=False)
        loc = urlsplit(r.headers["location"])
        c.post("/oauth/approve", data={"a": _approve_key(sent[0]), "decision": "allow"})
        w = c.get(loc.path.replace("/brain", "", 1) + "?" + loc.query, follow_redirects=False)
        code = parse_qs(urlsplit(w.headers["location"]).query)["code"][0]
        tok = c.post("/token", data={"grant_type": "authorization_code", "code": code,
                                     "redirect_uri": CALLBACK, "client_id": client_id,
                                     "code_verifier": verifier, "resource": BASE + "/mcp"}).json()
        bearer = {**H, "authorization": f"Bearer {tok['access_token']}"}
        assert c.post("/mcp", json=INIT, headers=bearer).status_code == 200
        names = {t["name"] for t in c.post("/mcp", json=LIST, headers=bearer).json()["result"]["tools"]}
        assert names == {"brain_context", "brain_search", "brain_read", "brain_write", "brain_append",
                         "brain_log", "brain_memory_proposal"}
        call = {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                "params": {"name": "brain_search", "arguments": {"query": "amoCRM"}}}
        res = c.post("/mcp", json=call, headers=bearer).json()["result"]
        assert "10-Projects/Oisha-OS.md" in json.dumps(res)


def test_build_app_requires_oauth(vault):
    with pytest.raises(RuntimeError):
        build_app(vault, None)


def test_deploy_exposes_only_loopback_oauth_port_and_never_the_private_key():
    root = Path(__file__).parents[1]
    unit = (root / "deploy/systemd/oisha-brain-mcp.service").read_text(encoding="utf-8")
    nginx = (root / "deploy/nginx-brain-mcp.conf").read_text(encoding="utf-8")
    assert "BRAIN_MCP_HOST=127.0.0.1" in unit and "NoNewPrivileges=true" in unit
    assert "127.0.0.1:8796" in nginx and "0.0.0.0" not in nginx + unit
    workflow = (root / ".github/workflows/hetzner-deploy.yml").read_text(encoding="utf-8")
    block = workflow[workflow.index("Second brain (Obsidian) ulagichi"):workflow.index("brain mcp public:")]
    assert "cat data/brain_vault_key.pub" in block
    assert "cat data/brain_vault_key)" not in block and "cat data/brain_vault_key " not in block


def test_review_fixes_secret_paths_links_and_names(vault):
    token = "ghp_" + "a" * 36
    with pytest.raises(VaultError):
        run(vault.write_new(f"{CLOUD_DIR}/{token}.md", "oddiy matn"))
    with pytest.raises(VaultError):
        run(vault.memory_proposal("mavzu", "taklif", target=token))
    # Two different notes never share one companion note.
    assert vault.additions_path("10-Projects/A - B.md") != vault.additions_path("10-Projects - A/B.md")
    # A link in the cloud folder cannot reach a protected note.
    link = vault.root / CLOUD_DIR / "ctx.md"
    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        link.symlink_to(vault.root / "90-AI/Context.md")
    except OSError as exc:
        if getattr(exc, "winerror", None) != 1314:
            raise
        # A real NTFS junction requires no symlink privilege.
        import _winapi

        _winapi.CreateJunction(str(vault.root / "90-AI"), str(link))
        link = link / "Context.md"
    relative = link.relative_to(vault.root).as_posix()
    with pytest.raises(VaultError):
        run(vault.append(relative, "yangi qator"))
    assert all(h["path"] != relative for h in vault.search("Jon Branding"))
    assert "yangi qator" not in (vault.root / "90-AI/Context.md").read_text(encoding="utf-8")


def test_git_timeout_is_a_refusal_not_a_crash(tmp_path, monkeypatch):
    def slow(*a, **k):
        raise subprocess.TimeoutExpired(cmd="git", timeout=180)

    git = GitSync(root=tmp_path / "v", remote=str(tmp_path / "none.git"))
    monkeypatch.setattr(subprocess, "run", slow)
    assert git.sync() is False and "timed out" in git.last_error
