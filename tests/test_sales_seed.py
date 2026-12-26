"""The daily report and callback roster read tables that only the start-up fill writes."""
import sqlite3
from datetime import datetime

from src.services.core.crm import sales_rnp, sales_seed
from src.services.core.leads import callback_roster


def _rows(db, sql, *args):
    with sqlite3.connect(db) as conn:
        return conn.execute(sql, args).fetchall()


def test_new_month_plan_reaches_the_daily_report(tmp_path):
    db = str(tmp_path / "crm.db")
    sales_seed.prepare(db)
    with sqlite3.connect(db) as conn:
        sales_seed.seed_month_targets(conn, "2027-01")
    month = datetime.now().strftime("%Y-%m")
    expected = sorted(t["target_revenue"] for t in sales_seed.DEFAULT_MONTHLY_TARGETS)
    for key in (month, "2027-01"):
        assert sorted(sales_rnp.load_targets(key, db).values()) == expected


def test_plan_set_by_hand_is_kept(tmp_path):
    db = str(tmp_path / "crm.db")
    sales_seed.prepare(db)
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE crm_sales_targets SET target_revenue = 7")
    sales_seed.prepare(db)
    assert {r[0] for r in _rows(db, "SELECT target_revenue FROM crm_sales_targets")} == {7}


def test_accounts_are_filled_for_the_callback_roster_and_have_no_pin(tmp_path):
    db = tmp_path / "crm.db"
    sales_seed.prepare(str(db))
    sales_seed.prepare(str(db))
    assert callback_roster._accounts(db) == {s["slug"]: s["role"] for s in sales_seed.INITIAL_SELLERS}
    assert {r[0] for r in _rows(db, "SELECT pin_hash FROM crm_seller_accounts")} == {sales_seed.LOCKED_PIN_HASH}


def test_departed_seller_is_not_restored(tmp_path):
    db = str(tmp_path / "crm.db")
    sales_seed.prepare(db)
    slug = sales_seed.INITIAL_SELLERS[-1]["slug"]
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE team_staff_changes (slug TEXT, action TEXT)")
        conn.execute("INSERT INTO team_staff_changes VALUES (?, 'left')", (slug,))
    sales_seed.prepare(db)
    assert not _rows(db, "SELECT 1 FROM crm_seller_accounts WHERE slug = ?", slug)
