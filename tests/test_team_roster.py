"""Unit tests for the Canonical Team Roster (Single Source of Truth)."""
from __future__ import annotations

import sqlite3
import pytest

from src.services.core.crm.team_roster import (
    CANONICAL_STAFF,
    EXCLUDED_NON_STAFF_SLUGS,
    find_staff,
    format_hermes_roster_markdown,
    get_active_staff,
    get_known_manager_tags,
    get_moizvonki_rep_map,
    get_moizvonki_rep_names,
    get_rep_tg_usernames,
)
from src.services.core.crm.caller_id_service import resolve_rep
from src.services.core.hermes_crm_bridge import HermesCrmBridge


def test_canonical_staff_contains_all_verified_members():
    staff = get_active_staff(include_owner=True, db_path="nonexistent.db")
    slugs = {m.slug for m in staff}
    assert slugs == {
        "baxtiyorjon",
        "tetamura",
        "sigmona",
        "omeganzerin",
        "kappanboy",
        "lambdina",
        "epsigul",
    }
    # Excluded former staff and client names must never appear
    for ex in EXCLUDED_NON_STAFF_SLUGS:
        assert ex not in slugs


def test_find_staff_resolves_by_slug_alias_tg_id_username_and_email():
    # By slug & alias
    assert find_staff("sigmona").slug == "sigmona"
    assert find_staff("Sigmon").slug == "sigmona"
    assert find_staff("Omeganzerim").slug == "omeganzerin"
    assert find_staff("Tetamura Tetarullayevna").slug == "tetamura"
    # Ishdan ketganlar roʻyxatda yoʻq
    assert find_staff("БЕТАЁР") is None
    assert find_staff("Alfatoybek") is None

    # By Telegram user_id
    assert find_staff(7100000002).slug == "sigmona"
    assert find_staff("7100000001").slug == "tetamura"

    # By Telegram @username
    assert find_staff("@SigmonJonbranding").slug == "sigmona"
    assert find_staff("@OmeganzerinJonbranding").slug == "omeganzerin"

    # By Moizvonki email
    assert find_staff("omeganzerin@jonbranding.uz").slug == "omeganzerin"
    assert find_staff("tetamura@jonbranding.uz").slug == "tetamura"
    assert find_staff("sigmona@jonbranding.uz").slug == "sigmona"

    # Excluded non-staff / clients must return None
    assert find_staff("Gammagul") is None
    assert find_staff("Rhonur") is None
    assert find_staff("Namunoy Testova") is None
    assert find_staff("dilnoza") is None


def test_db_overrides_merge_cleanly(tmp_path):
    db_file = tmp_path / "dialer.db"
    conn = sqlite3.connect(db_file)
    conn.execute(
        """
        CREATE TABLE crm_seller_accounts (
            slug TEXT PRIMARY KEY,
            name TEXT,
            rep_id INTEGER,
            phone TEXT,
            tg TEXT,
            role TEXT
        )
        """
    )
    conn.execute(
        "INSERT INTO crm_seller_accounts VALUES ('omeganzerin', 'Omeganzerin Omegayodova', 9000002, '+998770001009', '@OmeganNew', 'seller')"
    )
    # Excluded row in DB must be ignored
    conn.execute(
        "INSERT INTO crm_seller_accounts VALUES ('gammagul', 'Gammagul', 999, '+998900000000', '@gammagul', 'seller')"
    )
    conn.commit()
    conn.close()

    m = find_staff("omeganzerin", db_path=str(db_file))
    assert m is not None
    assert m.tg_username == "@OmeganNew"
    assert find_staff("gammagul", db_path=str(db_file)) is None


def test_caller_id_and_moizvonki_maps_use_ssot():
    rep_map = get_moizvonki_rep_map(db_path="nonexistent.db")
    assert "omeganzerin@jonbranding.uz" in rep_map
    assert "rhonur@jonbranding.uz" not in rep_map
    assert "gammagul@jonbranding.uz" not in rep_map

    resolved = resolve_rep("omeganzerin@jonbranding.uz")
    assert resolved["slug"] == "omeganzerin"
    assert resolve_rep("rhonur@jonbranding.uz")["slug"] == "unknown"


def test_rep_names_and_tg_usernames_and_manager_tags():
    names = get_moizvonki_rep_names(include_owner=False, db_path="nonexistent.db")
    assert names["tetamura@jonbranding.uz"] == "Tetamura Tetaborova"
    assert names["sigmona@jonbranding.uz"] == "Sigmona"
    assert names["omeganzerin@jonbranding.uz"] == "Omeganzerin"

    tg_map = get_rep_tg_usernames(db_path="nonexistent.db")
    assert tg_map["sigmon"] == "@SigmonJonbranding"
    assert tg_map["omeganzerin"] == "@OmeganzerinJonbranding"
    assert tg_map["tetamura"] == "@teta_yordamchi"

    tags = get_known_manager_tags(db_path="nonexistent.db")
    assert "omeganzerin" in tags
    assert "sigmon" in tags
    assert "gammagul" not in tags


def test_format_hermes_roster_markdown():
    md = format_hermes_roster_markdown(include_owner=False, db_path="nonexistent.db")
    assert "[Tetamura Tetaborova](tg://user?id=7100000001)" in md
    assert "[Omeganzerin Omegayodova](tg://user?id=7100000003)" in md
    assert "Baxtiyorjon Gaziyev" not in md


@pytest.mark.asyncio
async def test_hermes_crm_bridge_get_team_roster():
    bridge = HermesCrmBridge(api=None)
    res = await bridge.get_team_roster(include_owner=False, role="seller")
    assert res["success"] is True
    assert res["source"] == "team_roster_ssot"
    slugs = [s["slug"] for s in res["staff"]]
    assert slugs == ["tetamura", "sigmona", "omeganzerin"]
    assert "namunoy" in res["excluded_non_staff"]


def test_find_staff_by_tags_and_lead():
    from src.services.core.crm.team_roster import find_staff_by_tags, get_lead_assigned_seller

    assert find_staff_by_tags(["Omeganzerin", "Target", "Oisha"]).slug == "omeganzerin"
    assert find_staff_by_tags(["Sigmon", "PCG"]).slug == "sigmona"
    assert find_staff_by_tags(["Tetamura"]).slug == "tetamura"
    assert find_staff_by_tags(["namunoy_testova", "unknown"]) is None
    assert find_staff_by_tags([]) is None

    lead_sample = {
        "id": 59900019,
        "name": "Mirshod",
        "_embedded": {"tags": [{"name": "Target"}, {"name": "Omeganzerin"}]}
    }
    seller = get_lead_assigned_seller(lead_sample)
    assert seller is not None
    assert seller.slug == "omeganzerin"
    assert seller.name == "Omeganzerin Omegayodova"

