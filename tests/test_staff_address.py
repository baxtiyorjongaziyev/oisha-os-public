"""Tetamuraga murojaat: "Tetamurabonu" (h bilan), x harfli shakl yozilmaydi."""
from pathlib import Path
from types import SimpleNamespace

from src.services.core.crm.staff_address import address_name, address_name_of

ROOT = Path(__file__).resolve().parents[1]


def test_address_name_by_slug_and_name():
    assert address_name("tetamura") == "Tetamurabonu"
    assert address_name("Tetamura Tetaborova") == "Tetamurabonu"
    assert address_name("sigmona", "Sigmona") == "Sigmon"
    assert address_name("Sigmona Sigmayeva") == "Sigmon"
    assert address_name(None, "sotuvchisiz") == "sotuvchisiz"


def test_address_name_of_members():
    staff = SimpleNamespace(slug="tetamura", name="Tetamura Tetaborova")
    assert address_name_of(staff) == "Tetamurabonu"
    assert address_name_of({"key": "tetamura", "name": "Tetamura"}) == "Tetamurabonu"
    assert address_name_of({"key": "sigmona", "name": "Sigmona"}) == "Sigmon"
    assert address_name_of(SimpleNamespace(slug="omeganzerin", name="Omeganzerin X")) == "Omeganzerin"
    assert address_name_of(None, "Hurmatli hamkasb") == "Hurmatli hamkasb"


def test_no_hard_x_spelling_in_sent_text_or_prompts():
    """Bosh harfli "Tetan" + "ura" shakli kod va SOUL fayllarida boʻlmasin.

    Kichik harfli alias (kirgan matnni tanish uchun) ruxsat etiladi.
    """
    banned = "Tetan" + "ura"
    hits = []
    for base in ("src", "deploy"):
        for path in (ROOT / base).rglob("*"):
            if path.suffix not in {".py", ".md", ".txt", ".json", ".js", ".html"} or not path.is_file():
                continue
            if banned in path.read_text(encoding="utf-8", errors="ignore"):
                hits.append(str(path.relative_to(ROOT)))
    assert hits == []


def test_no_short_omeganzerin_forms():
    """Omeganzeringa qisqartma ism ("...axon", "...xon") kod va SOUL fayllarida boʻlmasin."""
    banned = ("Omegan" + "axon", "Omegan" + "xon", "Omegan" + "oy")
    hits = []
    for base in ("src", "deploy"):
        for path in (ROOT / base).rglob("*"):
            if path.suffix not in {".py", ".md", ".txt", ".json", ".js", ".html"} or not path.is_file():
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            if any(b in text for b in banned):
                hits.append(str(path.relative_to(ROOT)))
    assert hits == []
