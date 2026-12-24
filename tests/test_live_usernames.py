from src.services.core.crm import team_roster
from src.services.core.crm.live_usernames import read_seen, record_seen
from src.services.core.name_checks.mcp_reader import to_message

SIGMONA_ID = 7100000002


def test_record_and_read_seen(tmp_path):
    db = str(tmp_path / "crm.db")
    assert read_seen(db) == {}
    assert record_seen([(SIGMONA_ID, "@SigmonMenejer"), (None, "x"), (5, "")], db) == 1
    assert read_seen(db) == {SIGMONA_ID: "SigmonMenejer"}
    record_seen([(SIGMONA_ID, "SigmonYangi")], db)
    assert read_seen(db) == {SIGMONA_ID: "SigmonYangi"}


def test_roster_uses_username_seen_in_group(tmp_path):
    db = str(tmp_path / "crm.db")
    before = {m.slug: m.tg_username for m in team_roster.get_active_staff(db_path=db)}
    assert before["sigmona"] == "@SigmonJonbranding"

    record_seen([(SIGMONA_ID, "SigmonMenejer")], db)
    sellers = {m.slug: m for m in team_roster.get_active_staff(roles=["seller"], db_path=db)}
    assert sellers["sigmona"].tg_username == "@SigmonMenejer"
    assert sellers["omeganzerin"].tg_username == "@OmeganzerinJonbranding"  # koʻrilmagan: oʻzgarmaydi
    assert team_roster.get_rep_tg_usernames(db_path=db)["sigmon"] == "@SigmonMenejer"
    # eski username boʻyicha ham topiladi
    assert team_roster.find_staff("@SigmonJonbranding", db_path=db).slug == "sigmona"
    assert team_roster.find_staff("SigmonMenejer", db_path=db).slug == "sigmona"


def test_mcp_record_keeps_username():
    msg = to_message({"id": 1, "date": "2026-12-16T06:44:19+00:00", "sender_id": SIGMONA_ID,
                      "username": "SigmonMenejer", "text": "salom"})
    assert msg.username == "SigmonMenejer"
    assert to_message({"id": 2, "text": "x"}).username is None
