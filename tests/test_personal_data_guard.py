"""The guard must block real-looking data and never print it."""
import subprocess

import pytest

from scripts import check_personal_data as guard

# Built at run time so that this file itself stays clean.
REAL = "998" + "90" + "738" + "41" + "65"


def spaced(sep):
    return sep.join(["+998", "90", "738", "41", "65"])


@pytest.mark.parametrize("line", [
    f'phone = "+{REAL}"', spaced(" "), spaced("-"), "+998 (90) " + "738" + "-41-" + "65",
    "tel: " + REAL[3:], " ".join(["90", "738", "41", "65"]),
    "karta " + " ".join(["8600", "5729", "4816", "3097"]), "-".join(["5614", "5729", "4816", "3097"]),
])
def test_real_looking_values_are_found(line):
    assert guard.scan_line(line, set())


@pytest.mark.parametrize("line", [
    "+998 90 000 12 34", "+998900001234", "+998901234567", "+998 90 111 11 11", "id = 907384165",
    "8600 0000 0000 0001", "1798032490", "",
])
def test_fake_values_and_plain_ids_pass(line):
    assert guard.scan_line(line, set()) == []


@pytest.mark.parametrize("line", [
    "chat = -100" + "3851" + "307552", "https://t.me/c/" + "3851" + "307552/5", "ism.familiya@" + "jonbranding.uz",
])
def test_internal_chat_ids_and_staff_emails_are_found(line):
    assert guard.scan_line(line, set(), ("sigmon",))


@pytest.mark.parametrize("line", ["-1009000001001", "-1001234567890", "info@jonbranding.uz", "sigmona@jonbranding.uz"])
def test_neutral_chat_ids_and_emails_pass(line):
    assert guard.scan_line(line, set(), ("sigmon",)) == []


def test_private_values_are_found_when_the_file_is_present(tmp_path, monkeypatch, capsys):
    private = tmp_path / "private.json"
    private.write_text('{"alias.sigmon": "maxfiyism"}', encoding="utf-8")
    monkeypatch.setenv("OISHA_PRIVATE_IDENTITY_FILE", str(private))
    (tmp_path / "a.py").write_text("x = 'Maxfiyismga'\n", encoding="utf-8")
    assert guard.scan(tmp_path, ["a.py"]) == ["a.py:1: value from the private identity file"]


def test_allowlisted_company_number_passes():
    assert guard.scan_line(spaced(" "), {REAL[3:]}) == []


@pytest.mark.parametrize("name", [
    "clients.csv", "data/leads.xlsx", "a/b.session", "docs/contract.pdf", "backup.db", ".env", "apps/x/.env.local",
    "data/private_identity.json", "config/name_checks_seed.json", "data/tarqatish_qoidalari.json", "config/business_live_chats.json",
])
def test_private_and_data_files_are_blocked(tmp_path, name):
    assert guard.scan(tmp_path, [name])


def test_example_files_pass(tmp_path):
    assert guard.scan(tmp_path, [".env.example", "config/private_identity.example.json"]) == []


def test_cli_fails_without_printing_the_value(tmp_path, capsys):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "a.py").write_text(f'x = "+{REAL}"\n', encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "a.py"], check=True)
    assert guard.main(["x", str(tmp_path)]) == 1
    out = capsys.readouterr().out
    assert "a.py:1:" in out and REAL[5:] not in out
