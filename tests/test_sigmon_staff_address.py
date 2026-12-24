import asyncio
from datetime import datetime

import pytest

from src.services.core.staff_address import normalize_staff_address


@pytest.mark.parametrize("name", ["Sigmon" + "jon", "Sigmona" + "jon", "Sigmona‑jon", "SIGMOM" + "JON", "Сигмон" + "жон"])
def test_staff_nickname_becomes_sigmon(name):
    assert normalize_staff_address(f"Salom, {name}!") == "Salom, Sigmon!"


def test_handles_and_other_names_are_unchanged():
    text = "Sigmona, Epsiguljon, @Sigmon" + "jon @SigmonJonbranding"
    assert normalize_staff_address(text) == text


def test_checkin_drops_model_generated_wrong_greeting():
    from src.services.core.checkin_composer import compose_checkin

    alias = "Sigmon" + "jon"

    async def generate(prompt, **kwargs):
        assert "Menejer: Sigmon." in prompt
        return f"{alias}, Bugun qaysi mijoz bilan gaplashdingiz?"

    assert asyncio.run(compose_checkin(alias, datetime(2026, 12, 17, 12), None,
                                      context={}, generate=generate)) == "Bugun qaysi mijoz bilan gaplashdingiz?"


def test_sales_coach_normalizes_model_and_fallback():
    from src.services.core.sales_coach_reply import coach_reply

    alias = "Sigmon" + "jon"

    async def generate(prompt, **kwargs):
        return f"{alias}, mijozga qulay vaqtni so'rab ko'ring."

    async def missing(*args, **kwargs):
        return ""

    assert asyncio.run(coach_reply(alias, "Xabar", "Salom", generate=generate)).startswith("Sigmon,")
    assert asyncio.run(coach_reply(alias, "Xabar", "Salom", generate=missing)).startswith("Rahmat, Sigmon!")


def test_wrong_name_not_hardcoded_in_message_sources():
    from pathlib import Path
    import re

    root = Path(__file__).resolve().parents[1]
    wrong = re.compile(r"(?<![\w@/])sigmo[nm]" + r"jon(?![\w@/])", re.I)
    hits = [
        str(path.relative_to(root))
        for base in ("src", "deploy")
        for path in (root / base).rglob("*")
        if path.suffix in {".py", ".md", ".txt", ".json", ".js", ".html"} and path.is_file()
        and wrong.search(path.read_text(encoding="utf-8", errors="ignore"))
    ]
    assert hits == []
