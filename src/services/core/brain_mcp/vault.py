"""Cloud access to the owner's Git-synced Obsidian vault.

Keep desktop edits separate by pushing new inbox notes, companion additions,
cloud logs and proposals. Never overwrite existing notes. Reject secrets and
links, restrict protected edits to proposals and exclude hidden or archived data.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from typing import Any

TASHKENT = timezone(timedelta(hours=5))
CLOUD_DIR = "00-Inbox/Bulut AI"
ADDITIONS_DIR = CLOUD_DIR + "/Qoʻshimchalar"
ACTIVITY_LOG = "90-AI/Activity Log.md"
CLOUD_LOG = "90-AI/Activity Log (bulut).md"
CLOUD_PROPOSALS = "90-AI/Memory Proposals (bulut).md"
CORE_NOTES = (
    "90-AI/Context.md",
    "90-AI/Agent Protocol.md",
    "90-AI/Agent Registry.md",
    "90-AI/Decisions.md",
    "90-AI/Memory Capture Policy.md",
)
PROTECTED = {"90-AI/Context.md", "90-AI/Agent Protocol.md", "90-AI/Decisions.md"}
HISTORY_PARTS = {"archive", "_export", "arxiv"}
OPERATIONAL_NAMES = ("Activity Log", "Memory Intake", "Memory Proposals", "Decision Proposals")
MAX_READ = 200_000
MAX_WRITE = 50_000
SECRET_PATTERNS = [
    re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{35}\b"),            # Telegram bot token
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"),                    # OpenAI/Anthropic style keys
    re.compile(r"\b(?:ghp|gho|ghs|github_pat)_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),                  # Google API key
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\b1[A-Za-z0-9_-]{300,}={0,2}"),               # Telethon session strings
]


def _is_link(path: Path) -> bool:
    return path.is_symlink() or (os.name == "nt" and os.path.isjunction(path))


class VaultError(Exception):
    """A refused request; the message is shown to the AI client."""


def now_local() -> datetime:
    return datetime.now(TASHKENT)


def looks_secret(text: str) -> bool:
    return any(p.search(text or "") for p in SECRET_PATTERNS)


def _clean_name(name: str) -> str:
    name = re.sub(r"[\\/:*?\"<>|#^\[\]]", " ", name or "").strip(" .")
    return re.sub(r"\s+", " ", name)[:120]


@dataclass
class GitSync:
    """Clone, pull and push the vault with a deploy key. All calls are blocking."""

    root: Path
    remote: str
    branch: str = "master"
    ssh_key: Path | None = None
    known_hosts: Path | None = None
    author: str = "Oisha Brain (bulut)"
    email: str = "brain-bulut@oisha.local"
    last_sync: float | None = None
    last_error: str = ""
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def _env(self) -> dict[str, str]:
        env = dict(os.environ, GIT_TERMINAL_PROMPT="0",
                   GIT_AUTHOR_NAME=self.author, GIT_AUTHOR_EMAIL=self.email,
                   GIT_COMMITTER_NAME=self.author, GIT_COMMITTER_EMAIL=self.email)
        if self.ssh_key:
            hosts = f" -o UserKnownHostsFile={self.known_hosts}" if self.known_hosts else ""
            env["GIT_SSH_COMMAND"] = (f"ssh -i {self.ssh_key} -o IdentitiesOnly=yes "
                                      f"-o StrictHostKeyChecking=accept-new -o BatchMode=yes{hosts}")
        return env

    def _git(self, *args: str, cwd: Path | None = None, check: bool = True) -> subprocess.CompletedProcess:
        try:
            proc = subprocess.run(["git", *args], check=False, cwd=str(cwd or self.root), env=self._env(),
                                  capture_output=True, text=True, timeout=180)
        except subprocess.TimeoutExpired as exc:
            raise VaultError(f"git {args[0]} timed out") from exc
        if check and proc.returncode != 0:
            # Only the first line, without URLs or keys, reaches logs and clients.
            first = (proc.stderr or proc.stdout or "").strip().splitlines()[:1]
            raise VaultError(f"git {args[0]} failed: {first[0][:160] if first else proc.returncode}")
        return proc

    @property
    def ready(self) -> bool:
        return (self.root / ".git").is_dir()

    def ensure_clone(self) -> bool:
        if self.ready:
            return True
        self.root.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._git("clone", "--depth", "50", "--branch", self.branch, self.remote, str(self.root),
                      cwd=self.root.parent)
        except VaultError as exc:
            self.last_error = str(exc)
            return False
        self.last_error = ""
        return True

    def sync(self) -> bool:
        """Pull the computer's changes (rebasing our own unpushed commits) and push ours."""
        with self._lock:
            if not self.ensure_clone():
                return False
            try:
                self._pull_push()
            except VaultError as exc:
                self.last_error = str(exc)
                return False
            self.last_sync, self.last_error = time.time(), ""
            return True

    def _pull_push(self) -> None:
        pull = self._git("pull", "--rebase", "--autostash", "origin", self.branch, check=False)
        if pull.returncode != 0:
            self._git("rebase", "--abort", check=False)
            raise VaultError("git pull failed: " + ((pull.stderr or "").strip().splitlines() or ["?"])[0][:160])
        ahead = self._git("rev-list", "--count", f"origin/{self.branch}..HEAD", check=False)
        if ahead.returncode == 0 and ahead.stdout.strip() not in {"", "0"}:
            self._git("push", "origin", f"HEAD:{self.branch}")

    def commit(self, rel_paths: list[str], message: str) -> bool:
        """Commit our files and push. Returns False when the push must wait for the
        next sync round (the commit itself is kept and pushed then)."""
        with self._lock:
            self._git("add", "--", *rel_paths)
            self._git("commit", "-m", message, "--", *rel_paths)
            for _ in range(2):   # the computer may push in between: one more round
                try:
                    self._pull_push()
                except VaultError as exc:
                    self.last_error = str(exc)
                    continue
                self.last_sync, self.last_error = time.time(), ""
                return True
            return False


class BrainVault:
    """Read the vault and write only cloud-owned files."""

    def __init__(self, root: Path, git: GitSync | None = None, agent: str = "claude-ai") -> None:
        self.root = Path(root)
        self.git = git
        self.agent = agent
        self._write_lock = asyncio.Lock()

    # ---- paths ----------------------------------------------------------------
    @property
    def ready(self) -> bool:
        return self.root.is_dir() and (self.git is None or self.git.ready)

    def _require_ready(self) -> None:
        if not self.ready:
            raise VaultError("Eslatmalar hali serverga yuklanmagan (GitHub kaliti kutilmoqda). Keyinroq urinib koʻring.")

    @staticmethod
    def normalize(path: str) -> str:
        raw = (path or "").replace("\\", "/").strip().lstrip("/")
        if not raw:
            raise VaultError("Path is empty")
        parts = PurePosixPath(raw).parts
        if any(p in {"..", "."} for p in parts):
            raise VaultError("Path may not contain '..'")
        rel = "/".join(parts)
        if not rel.lower().endswith(".md"):
            rel += ".md"
        return rel

    @staticmethod
    def is_history(rel: str) -> bool:
        return any(p.lower() in HISTORY_PARTS for p in PurePosixPath(rel).parts[:-1])

    @staticmethod
    def is_hidden(rel: str) -> bool:
        return any(p.startswith(".") for p in PurePosixPath(rel).parts)

    @staticmethod
    def is_operational(rel: str) -> bool:
        name = PurePosixPath(rel).stem
        return rel.startswith("90-AI/") and name.startswith(OPERATIONAL_NAMES)

    def _resolve(self, rel: str) -> Path:
        # A link could point a cloud path at a protected note, so links are closed.
        step = self.root
        for part in PurePosixPath(rel).parts:
            step = step / part
            if _is_link(step):
                raise VaultError("Links inside the vault are closed")
        full = (self.root / rel).resolve()
        if self.root.resolve() not in full.parents:
            raise VaultError("Path is outside the vault")
        return full

    def _readable(self, path: str) -> tuple[str, Path]:
        rel = self.normalize(path)
        if self.is_hidden(rel) or self.is_history(rel):
            raise VaultError("Archives, exports and hidden folders are closed")
        return rel, self._resolve(rel)

    @staticmethod
    def additions_path(rel: str) -> str:
        # The hash keeps "A/B - C.md" and "A - B/C.md" apart.
        tag = hashlib.sha256(rel.encode("utf-8")).hexdigest()[:8]
        return f"{ADDITIONS_DIR}/{_clean_name(rel[:-3].replace('/', ' - '))[:100]} {tag}.md"

    # ---- reading ----------------------------------------------------------------
    def _iter_notes(self, include_history: bool, include_operational: bool):
        for full in sorted(self.root.rglob("*.md")):
            rel = full.relative_to(self.root).as_posix()
            if self.is_hidden(rel) or any(
                    _is_link(self.root / PurePosixPath(*PurePosixPath(rel).parts[:i]))
                    for i in range(1, len(PurePosixPath(rel).parts) + 1)):
                continue
            if self.is_history(rel) and not include_history:
                continue
            if self.is_operational(rel) and not include_operational:
                continue
            yield rel, full

    def _tail(self, rel: str, lines: int) -> list[str]:
        full = self.root / rel
        if not full.is_file():
            return []
        rows = [r for r in full.read_text(encoding="utf-8", errors="replace").splitlines()
                if r.strip().startswith(("-", "|", "*")) or re.match(r"^\d{4}-\d{2}-\d{2}", r.strip())]
        return rows[-lines:]

    def context(self) -> dict[str, Any]:
        self._require_ready()
        synced = self.git.last_sync if self.git else None
        return {
            "core_notes": [p for p in CORE_NOTES if (self.root / p).is_file()],
            "folders": sorted(p.name for p in self.root.iterdir()
                              if p.is_dir() and not p.name.startswith(".")),
            "recent_activity": self._tail(ACTIVITY_LOG, 15) + self._tail(CLOUD_LOG, 10),
            "cloud_folder": CLOUD_DIR,
            "synced_at": (datetime.fromtimestamp(synced, TASHKENT).strftime("%Y-%m-%d %H:%M")
                          if synced else None),
            "rules": ("New notes and additions go to the cloud folder; existing notes are never "
                      "overwritten; protected notes change only via brain_memory_proposal; "
                      "never store secrets."),
        }

    def search(self, query: str, limit: int = 5, include_history: bool = False,
               include_operational: bool = False) -> list[dict[str, Any]]:
        self._require_ready()
        words = [w for w in (query or "").lower().split() if w]
        if not words:
            raise VaultError("Query is empty")
        limit = max(1, min(int(limit or 5), 25))
        hits = []
        for rel, full in self._iter_notes(include_history, include_operational):
            name = rel.lower()
            try:
                text = full.read_text(encoding="utf-8", errors="replace")[:MAX_READ]
            except OSError:
                continue
            low = text.lower()
            score = sum(3 for w in words if w in name) + sum(min(low.count(w), 10) for w in words)
            if score and all(w in name or w in low for w in words):
                at = min((low.find(w) for w in words if w in low), default=-1)
                snippet = text[max(0, at - 80): at + 220].replace("\n", " ").strip() if at >= 0 else ""
                hits.append({"path": rel, "score": score, "snippet": snippet})
        hits.sort(key=lambda h: (-h["score"], h["path"]))
        return hits[:limit]

    def read(self, path: str) -> dict[str, Any]:
        self._require_ready()
        rel, full = self._readable(path)
        if not full.is_file():
            raise VaultError(f"Note not found: {rel}")
        text = full.read_text(encoding="utf-8", errors="replace")
        out = {"path": rel, "content": text[:MAX_READ], "truncated": len(text) > MAX_READ}
        extra = self.root / self.additions_path(rel)
        if not rel.startswith(CLOUD_DIR + "/") and extra.is_file():
            out["cloud_additions"] = extra.read_text(encoding="utf-8", errors="replace")[:MAX_READ]
        return out

    # ---- writing (cloud-owned files only) --------------------------------------
    def _check_text(self, text: str) -> str:
        text = (text or "").strip()
        if not text:
            raise VaultError("Text is empty")
        if len(text) > MAX_WRITE:
            raise VaultError(f"Text is longer than {MAX_WRITE} characters")
        if looks_secret(text):
            raise VaultError("Text looks like a password, token or key; secrets are never stored")
        return text

    async def _commit(self, rel_paths: list[str], message: str) -> bool:
        """True when GitHub has the change; False means it goes with the next sync."""
        if self.git is None:
            return True
        return await asyncio.to_thread(self.git.commit, rel_paths, message)

    def _stamp(self) -> str:
        return now_local().strftime("%Y-%m-%d %H:%M")

    # File work runs in a thread so the event loop never blocks on disk or git.
    def _create_file(self, rel: str, text: str) -> None:
        full = self._resolve(rel)
        if full.exists():
            raise VaultError(f"Note already exists: {rel}. Use brain_append to add to it.")
        full.parent.mkdir(parents=True, exist_ok=True)
        with full.open("x", encoding="utf-8") as fh:
            fh.write(text)

    def _append_file(self, rel: str, first_text: str, text: str) -> None:
        full = self._resolve(rel)
        full.parent.mkdir(parents=True, exist_ok=True)
        head = "" if full.exists() else first_text
        with full.open("a", encoding="utf-8") as fh:
            fh.write(head + text)

    async def write_new(self, path: str, content: str) -> dict[str, Any]:
        self._require_ready()
        content = self._check_text(content)
        if looks_secret(path):
            raise VaultError("Path looks like a password, token or key; secrets are never stored")
        rel = self.normalize(path)
        if not rel.startswith(CLOUD_DIR + "/"):
            rel = f"{CLOUD_DIR}/{_clean_name(PurePosixPath(rel).stem)}.md"
        if self.is_hidden(rel) or self.is_history(rel):
            raise VaultError("Hidden or archive paths are closed")
        header = f"> Manba: {self.agent}, {self._stamp()} (bulut)\n\n"
        async with self._write_lock:
            await asyncio.to_thread(self._create_file, rel, header + content + "\n")
            pushed = await self._commit([rel], f"brain(bulut): yangi nota {PurePosixPath(rel).name}")
        return {"path": rel, "status": "created", "pushed": pushed}

    async def append(self, path: str, text: str) -> dict[str, Any]:
        self._require_ready()
        text = self._check_text(text)
        rel, full = self._readable(path)
        if rel in PROTECTED:
            raise VaultError("This note is protected; use brain_memory_proposal for changes")
        if not await asyncio.to_thread(full.is_file):
            raise VaultError(f"Note not found: {rel}. Use brain_write for a new note.")
        target = rel if rel.startswith(CLOUD_DIR + "/") else self.additions_path(rel)
        first = f"# Qoʻshimchalar: [[{PurePosixPath(rel).stem}]]\n\nAsosiy nota: `{rel}`\n"
        block = f"\n## {self._stamp()} ({self.agent})\n\n{text}\n"
        async with self._write_lock:
            await asyncio.to_thread(self._append_file, target, first, block)
            pushed = await self._commit([target], f"brain(bulut): qoʻshimcha {PurePosixPath(rel).name}")
        return {"path": rel, "written_to": target, "status": "appended", "pushed": pushed}

    async def _append_line(self, rel: str, title: str, line: str, message: str) -> dict[str, Any]:
        self._require_ready()
        async with self._write_lock:
            await asyncio.to_thread(self._append_file, rel, f"# {title}\n\n", line + "\n")
            pushed = await self._commit([rel], message)
        return {"path": rel, "status": "saved", "pushed": pushed}

    async def log(self, action: str, detail: str = "") -> dict[str, Any]:
        action = _clean_name(self._check_text(action))[:80]
        detail = " ".join(self._check_text(detail).split())[:500] if (detail or "").strip() else ""
        line = f"- {self._stamp()} | {self.agent} | {action}" + (f" | {detail}" if detail else "")
        return await self._append_line(CLOUD_LOG, "Activity Log (bulut)", line, "brain(bulut): log")

    async def memory_proposal(self, subject: str, proposal: str, reason: str = "",
                              target: str = "") -> dict[str, Any]:
        subject = " ".join(self._check_text(subject).split())[:120]
        proposal = self._check_text(proposal)
        parts = [f"\n## {self._stamp()} | {self.agent} | {subject}", "", proposal]
        if (reason or "").strip():
            parts += ["", "Sabab: " + self._check_text(reason)]
        if (target or "").strip():
            if looks_secret(target):
                raise VaultError("Target looks like a password, token or key; secrets are never stored")
            parts += ["", "Qayerga: `" + self.normalize(target) + "`"]
        parts += ["", "Holat: owner tasdigʻi kutilmoqda"]
        return await self._append_line(CLOUD_PROPOSALS, "Memory Proposals (bulut)", "\n".join(parts),
                                       "brain(bulut): memory proposal")
