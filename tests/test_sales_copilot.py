import sqlite3

from src.services.core.sales_staff_copilot import bind_and_welcome_staff


def _make_db(path):
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE users (user_id INTEGER PRIMARY KEY, username TEXT, first_name TEXT,"
        " role TEXT, position TEXT, created_at TEXT)"
    )
    conn.execute("CREATE TABLE kv_settings (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT)")
    conn.commit()
    conn.close()


def test_bind_and_welcome_staff_binds_once(tmp_path):
    db = tmp_path / "bot.db"
    _make_db(db)
    dialer = tmp_path / "dialer.db"

    is_new, intro = bind_and_welcome_staff(123456, "@SigmonJonbranding", "Sigmona", str(db), str(dialer))
    assert is_new is True
    assert intro

    conn = sqlite3.connect(db)
    kv = dict(conn.execute("SELECT key, value FROM kv_settings").fetchall())
    role = conn.execute("SELECT role FROM users WHERE user_id = 123456").fetchone()[0]
    conn.close()
    assert kv["STAFF_USER_ID_SIGMON"] == "123456"
    assert kv["STAFF_INTRO_SENT_123456"] == "1"
    assert role == "closer"

    # Second call: already introduced, no intro message again
    assert bind_and_welcome_staff(123456, "SigmonJonbranding", "Sigmona", str(db), str(dialer)) == (False, "")


def test_bind_and_welcome_staff_ignores_empty_user():
    assert bind_and_welcome_staff(0, "x", "y") == (False, "")


def test_other_staff_is_never_bound_or_found_as_sigmon(tmp_path):
    """Boshqa xodim Sigmon IDsiga tushib qolmaydi va Sigmon deb yozib qoʻyilmaydi."""
    from src.services.core.sales_staff_copilot import get_known_staff_user_id

    db = tmp_path / "bot.db"
    _make_db(db)
    dialer = tmp_path / "dialer.db"
    bind_and_welcome_staff(111, "@SigmonJonbranding", "Sigmona", str(db), str(dialer))
    bind_and_welcome_staff(222, "@OmeganzerinJonbranding", "Omeganzerin", str(db), str(dialer))

    conn = sqlite3.connect(db)
    kv = dict(conn.execute("SELECT key, value FROM kv_settings").fetchall())
    conn.close()
    assert kv["STAFF_USER_ID_SIGMON"] == "111"
    assert get_known_staff_user_id("@OmeganzerinJonbranding", db_path=str(db)) == 222
    assert get_known_staff_user_id("@boshqa_odam", db_path=str(db)) is None
    assert get_known_staff_user_id("@SigmonJonbranding", db_path=str(db)) == 111
