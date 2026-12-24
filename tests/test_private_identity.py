"""Private identities must fail closed: a missing value never matches a real person."""
import json
import re
from pathlib import Path

import pytest

from src import private_identity as pi

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "private_identity.json"
EXAMPLE = ROOT / "config" / "private_identity.example.json"


@pytest.fixture
def load(monkeypatch):
    """Reload the module cache from a given document and restore it afterwards."""
    def _load(raw=None, file=None):
        monkeypatch.delenv("OISHA_PRIVATE_IDENTITY_JSON", raising=False)
        if raw is not None:
            monkeypatch.setenv("OISHA_PRIVATE_IDENTITY_JSON", raw)
        if file is not None:
            monkeypatch.setenv("OISHA_PRIVATE_IDENTITY_FILE", str(file))
        pi._load.cache_clear()
        pi._aliases.cache_clear()
    yield _load
    monkeypatch.undo()
    pi._load.cache_clear()
    pi._aliases.cache_clear()


def assert_unset():
    a, b = pi.private_int("staff.a.telegram_id"), pi.private_int("staff.b.telegram_id")
    assert a < 0 and b < 0 and a != b
    assert pi.private_phone("staff.a.phone") == ""
    assert pi.private_list("excluded.phones") == []


def test_missing_file_is_unset(load, tmp_path):
    load(file=tmp_path / "absent.json")
    assert_unset()


@pytest.mark.parametrize("raw", ["{broken", "[]", '"text"', "{}"])
def test_malformed_document_is_unset(load, raw):
    load(raw=raw)
    assert_unset()


@pytest.mark.parametrize("value", [0, -5, "7100000001", None, True, 1.5])
def test_wrong_id_type_never_becomes_an_id(load, value):
    load(raw=json.dumps({"staff.a.telegram_id": value}))
    assert pi.private_int("staff.a.telegram_id") < 0


def test_error_log_does_not_quote_the_document(load, caplog):
    load(raw='{"staff.a.phone": "+998900001234"')
    pi.private_phone("staff.a.phone")
    assert "1234" not in caplog.text


def test_inline_json_wins_over_file(load):
    load(raw='{"staff.a.telegram_id": 7100000099}', file=FIXTURE)
    assert pi.private_int("staff.a.telegram_id") == 7100000099
    assert pi.private_str("staff.a.telegram_id") == "7100000099"


def test_example_lists_every_key_and_holds_no_values():
    example = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    # Tests run on the neutral stand-ins, so the fixture has no aliases.
    assert {k for k in example if not k.startswith("alias.")} == set(fixture)
    assert not any(example.values())


ALIASES = json.dumps({"alias.sigmon": "haqiqiy", "alias.9000001001": "1234500042"})


def test_alias_restores_private_names_in_every_case(load):
    load(raw=ALIASES)
    assert pi.real_text("Sigmona, sigmona@x.uz, SIGMON_PIN") == "Haqiqiya, haqiqiya@x.uz, HAQIQIY_PIN"


def test_alias_restores_chat_ids_but_not_parts_of_longer_numbers(load):
    load(raw=ALIASES)
    assert pi.real_id(-1009000001001) == -1001234500042
    assert pi.real_text("t.me/c/9000001001/5 telegram:-1009000001001:115") == (
        "t.me/c/1234500042/5 telegram:-1001234500042:115")
    assert pi.real_text("19000001001 90000010012") == "19000001001 90000010012"


@pytest.mark.parametrize("raw", ["{}", '{"alias.sigmon": ""}', '{"alias.sigmon": 5}', "{broken"])
def test_missing_alias_keeps_the_neutral_value(load, raw):
    load(raw=raw)
    assert pi.real_text("Sigmona") == "Sigmona"
    assert pi.real_id(-1009000001001) == -1009000001001


def test_example_lists_every_alias_used_by_the_code():
    """The deploy gate compares the server file with the example, so nothing may be left out."""
    keys = [k[6:] for k in json.loads(EXAMPLE.read_text(encoding="utf-8")) if k.startswith("alias.")]
    used = set()
    for folder in ("src", "scripts", "deploy", "config"):
        for path in (ROOT / folder).rglob("*"):
            if path.suffix in {".py", ".md", ".html", ".js", ".json", ".conf"} and path.name != EXAMPLE.name:
                used |= set(re.findall(r"(?<!\d)(?:100)?(9000001\d{3})(?!\d)", path.read_text(encoding="utf-8", errors="ignore")))
    assert used and used <= set(keys)
