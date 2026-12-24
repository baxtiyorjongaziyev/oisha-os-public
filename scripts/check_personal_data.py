"""Block real phone numbers, bank cards, chat IDs, staff emails and client data files.

Usage: python scripts/check_personal_data.py [ROOT]

Scans every git-tracked file. Findings are printed as ``path:line: rule`` only; the
value itself is never printed, because CI logs of a public repository are public.

Test data must use an obviously fake number: subscriber part starting with 000
(``+998 90 000 12 34``), at most two distinct digits, or a sequence such as 1234567.
Public company numbers go to ``config/public_phone_allowlist.txt``.

Internal chat IDs are written as ``-1009000001xxx`` and staff as neutral stand-ins, see
``src/private_identity.py``. On a computer that has the private identity file
(``OISHA_PRIVATE_IDENTITY_FILE`` or ``data/private_identity.json``) its real names and
numbers are searched for as well. CI does not have that file, so review names by eye.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

SEP = r"[\s().\-\\\u00a0]{0,3}"
OPERATORS = r"(?:20|33|50|55|61|62|65|66|67|69|7\d|87|88|9[013-57-9])"
INTL = re.compile(rf"(?<!\d)998{SEP}(\d{{2}}){SEP}(\d{{3}}){SEP}(\d{{2}}){SEP}(\d{{2}})(?!\d)")
BARE = re.compile(rf"(?<![\d.\-/#])({OPERATORS})[\s\-)]{{0,2}}(\d{{3}})([\s\-]?)(\d{{2}})[\s\-]?(\d{{2}})(?!\d)")
PHONE_WORD = re.compile(r"phone|telefon|\btel\b|raqam|mobile|телефон|номер|рақам|ракам", re.I)
CARD = re.compile(r"(?<!\d)(?:8600|9860|5614|6262|5440)(?:[ \-]?\d{4}){3}(?!\d)")
CHAT_ID = re.compile(r"(?<!\d)-100(\d{10})(?!\d)|t\.me/c/(\d{9,})(?!\d)")
WORK_EMAIL = re.compile(r"\b([\w.+-]+)@jonbranding\.uz\b", re.I)
# Public or invented mailboxes; staff ones use the stand-ins from the example file.
PUBLIC_MAILBOXES = {"info", "admin", "baxtiyor", "baxtiyorjon", "baxtiyorjongaziyev", "botir", "default", "new", "zarina"}
SEQUENCES = ("1234567", "2345678", "3456789", "7654321", "9876543", "1112233", "2223344", "3334455",
             "4445566", "5556677", "7776655")
DATA_SUFFIXES = {".csv", ".tsv", ".xlsx", ".xls", ".ods", ".db", ".sqlite", ".sqlite3", ".session", ".vcf",
                 ".dump", ".jsonl", ".parquet", ".pdf", ".docx", ".doc", ".zip", ".tar", ".gz", ".bak"}
ALLOWED_DATA = re.compile(r"^\.agents/lessons\.jsonl$|^\.(?:agents|claude)/skills/show-me-your-work/")
PRIVATE_PATHS = re.compile(
    r"(?:^|/)\.env(?!\.example$)(?:\.|$)|^data/private_identity\.json$|^config/name_checks_seed\.json$|^(?:data|config)/(?:tarqatish_qoidalari|business_live_chats)\.json$"
)
BINARY_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".woff", ".woff2", ".ttf", ".webp", ".mp4"}
# Generated or third-party numeric tables: no personal data, many false positives.
SKIP_CONTENT = re.compile(r"(?:^|/)pnpm-lock\.yaml$|/font-index\.json$|\.svg$")


def is_sample(subscriber: str) -> bool:
    """True for a 7-digit subscriber part that is clearly invented."""
    return subscriber.startswith("000") or len(set(subscriber)) <= 2 or subscriber[:6] in {s[:6] for s in SEQUENCES}


def load_allowlist(root: Path) -> set[str]:
    path = root / "config" / "public_phone_allowlist.txt"
    if not path.is_file():
        return set()
    lines = path.read_text(encoding="utf-8").splitlines()
    return {re.sub(r"\D", "", ln)[-9:] for ln in lines if ln.strip() and not ln.lstrip().startswith("#")}


def is_sample_chat(digits: str) -> bool:
    return digits.startswith("900000") or "1234" in digits or "9876" in digits or len(set(digits)) <= 2


def load_stand_ins(root: Path) -> tuple[str, ...]:
    path = root / "config" / "private_identity.example.json"
    if not path.is_file():
        return ()
    return tuple(k[6:] for k in json.loads(path.read_text(encoding="utf-8")) if k.startswith("alias."))


def load_private_words(root: Path) -> re.Pattern[str] | None:
    """Real values from the private file, when this computer has it."""
    path = Path(os.getenv("OISHA_PRIVATE_IDENTITY_FILE", "") or root / "data" / "private_identity.json")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    # Short words such as three-letter syllables would match ordinary text.
    words = [v for k, v in data.items() if k.startswith("alias.") and isinstance(v, str) and len(v) > 6]
    return re.compile("(?<![^\\W_])(?:" + "|".join(map(re.escape, words)) + ")", re.I) if words else None


def scan_line(line: str, allowed: set[str], stand_ins: tuple[str, ...] = ()) -> list[str]:
    found = []
    for m in CHAT_ID.finditer(line):
        if not is_sample_chat(m[1] or m[2]):
            found.append("real-looking chat ID")
    for m in WORK_EMAIL.finditer(line):
        if m[1].lower() not in PUBLIC_MAILBOXES and not m[1].lower().startswith(stand_ins or ("\0",)):
            found.append("staff email")
    spans = []
    for m in INTL.finditer(line):
        spans.append(m.span())
        number = "".join(m.groups())
        if number not in allowed and not is_sample(number[2:]):
            found.append("real-looking phone number")
    for m in BARE.finditer(line):
        if any(a <= m.start() < b for a, b in spans):
            continue
        number = m[1] + m[2] + m[4] + m[5]
        # A bare 9-digit run is usually an ID; treat it as a phone only with phone context.
        if (m[3] or PHONE_WORD.search(line)) and number not in allowed and not is_sample(number[2:]):
            found.append("real-looking phone number")
    for m in CARD.finditer(line):
        digits = re.sub(r"\D", "", m[0])
        if "0000000" not in digits and "1234" not in digits:
            found.append("bank card number")
    return found


def tracked_files(root: Path) -> list[str]:
    out = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], capture_output=True, check=True)
    return [f for f in out.stdout.decode("utf-8").split("\0") if f]


def scan(root: Path, files: list[str]) -> list[str]:
    allowed = load_allowlist(root)
    stand_ins = load_stand_ins(root)
    private_words = load_private_words(root)
    problems = []
    for name in files:
        path = root / name
        if PRIVATE_PATHS.search(name):
            problems.append(f"{name}: private file must not be committed")
            continue
        if path.suffix.lower() in DATA_SUFFIXES and not ALLOWED_DATA.search(name):
            problems.append(f"{name}: data or document file must not be committed")
            continue
        if path.suffix.lower() in BINARY_SUFFIXES or SKIP_CONTENT.search(name) or not path.is_file():
            continue
        for i, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            problems += [f"{name}:{i}: {rule}" for rule in scan_line(line, allowed, stand_ins)]
            if private_words and private_words.search(line):
                problems.append(f"{name}:{i}: value from the private identity file")
    return problems


def main(argv: list[str]) -> int:
    root = Path(argv[1]) if len(argv) > 1 else Path(__file__).resolve().parents[1]
    problems = scan(root, tracked_files(root))
    for p in problems:
        print(p)
    print(f"personal-data guard: {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
