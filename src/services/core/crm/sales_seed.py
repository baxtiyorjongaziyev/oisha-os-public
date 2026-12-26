"""Sotuvchilar roʻyxati va oylik sotuv rejasini bazaga yozish.

``data/crm_dialer.db`` dagi ikki jadvalni jonli ishlar oʻqiydi:
``crm_seller_accounts`` (jamoa roʻyxati, qayta qoʻngʻiroq) va
``crm_sales_targets`` (kunlik sotuv hisoboti, egasi paneli). Ular har ishga
tushishda shu yerda toʻldiriladi.
"""
from __future__ import annotations

import logging
import os
import sqlite3
from contextlib import closing
from datetime import datetime
from typing import Any, Dict, List, Optional

from src.private_identity import private_int, private_phone, real_text

logger = logging.getLogger(__name__)

DB_PATH = "data/crm_dialer.db"
# ``pin_hash`` is NOT NULL in the existing table; this value never matches a PIN.
LOCKED_PIN_HASH = "!locked"

INITIAL_SELLERS: List[Dict[str, Any]] = [
    {
        "slug": "baxtiyorjon",
        "name": "Baxtiyorjon Gaziyev",
        "rep_id": private_int("staff.baxtiyorjon.amocrm_id"),
        "phone": private_phone("staff.baxtiyorjon.phone"),
        "tg": "@baxtiyorgaziyev",
        "role": "admin",
    },
    {
        "slug": real_text("tetamura"),
        "name": real_text("Tetamura Tetaborova"),
        "rep_id": private_int("staff.tetamura.amocrm_id"),
        "phone": private_phone("staff.tetamura.phone"),
        "tg": real_text("@teta_yordamchi"),
        "role": "seller",
    },
    {
        "slug": real_text("sigmona"),
        "name": real_text("Sigmona Sigmayeva"),
        "rep_id": 9000001,
        "phone": private_phone("staff.sigmona.phone"),
        "tg": real_text("@SigmonJonbranding"),
        "role": "seller",
    },
    {
        "slug": real_text("omeganzerin"),
        "name": real_text("Omeganzerin Omegayodova"),
        "rep_id": 9000002,
        "phone": private_phone("staff.omeganzerin.phone"),
        "tg": real_text("@OmeganzerinJonbranding"),
        "role": "seller",
    },
    {
        "slug": real_text("kappanboy"),
        "name": real_text("Kappanboy Gaziyev"),
        "rep_id": 9000003,
        "phone": private_phone("staff.kappanboy.phone"),
        "tg": real_text("@kappan_kappayo"),
        "role": "specialist",
    },
]

DEFAULT_MONTHLY_TARGETS = [
    {"seller_name": real_text("Tetamura Tetaborova"), "target_revenue": 200000000.0, "target_deals": 18},
    {"seller_name": real_text("Sigmona"), "target_revenue": 150000000.0, "target_deals": 12},
    {"seller_name": real_text("Omeganzerin"), "target_revenue": 100000000.0, "target_deals": 8},
]


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ).fetchone() is not None


def create_accounts_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS crm_seller_accounts (
            slug TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            rep_id INTEGER NOT NULL,
            phone TEXT NOT NULL,
            tg TEXT,
            role TEXT NOT NULL DEFAULT 'seller',
            pin_hash TEXT NOT NULL,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        """
    )


def seed_or_refresh_sellers(conn: sqlite3.Connection) -> None:
    _seed_or_refresh(conn)
    drop_departed_sellers(conn)


def drop_departed_sellers(conn: sqlite3.Connection) -> None:
    """Oisha orqali boʻshatilganlarning kirishi qayta tiklanmasin (``team_staff_changes``)."""
    if not _has_table(conn, "team_staff_changes"):
        return
    if _has_table(conn, "crm_seller_sessions"):
        conn.execute(
            "DELETE FROM crm_seller_sessions WHERE seller_slug IN"
            " (SELECT slug FROM team_staff_changes WHERE action = 'left')"
        )
    conn.execute(
        "DELETE FROM crm_seller_accounts WHERE slug IN"
        " (SELECT slug FROM team_staff_changes WHERE action = 'left')"
    )


def _seed_or_refresh(conn: sqlite3.Connection) -> None:
    insert_sql = """
        INSERT INTO crm_seller_accounts (slug, name, rep_id, phone, tg, role, pin_hash)
        VALUES (?, ?, ?, ?, ?, ?, ?)
    """
    count = conn.execute("SELECT COUNT(*) as c FROM crm_seller_accounts").fetchone()["c"]
    if count == 0:
        for s in INITIAL_SELLERS:
            conn.execute(
                insert_sql,
                (s["slug"], s["name"], s["rep_id"], s["phone"], s["tg"], s["role"], LOCKED_PIN_HASH),
            )
        return

    # Tasdiqlangan ism, telefon va Telegram maʼlumotlarini yangilash.
    for s in INITIAL_SELLERS:
        conn.execute(
            "UPDATE crm_seller_accounts SET name = ?, phone = ?, tg = ? WHERE slug = ?",
            (s["name"], s["phone"], s["tg"], s["slug"]),
        )
    # Ishdan ketgan xodimlar: akkaunt va sessiyalar oʻchiriladi.
    if _has_table(conn, "crm_seller_sessions"):
        conn.execute(real_text("DELETE FROM crm_seller_sessions WHERE seller_slug IN ('rhonur', 'gammagul')"))
    conn.execute(real_text("DELETE FROM crm_seller_accounts WHERE slug IN ('rhonur', 'gammagul')"))
    # Kappanboy keyin qoʻshilgan: eski bazada boʻlmasligi mumkin.
    kappanboy = next(s for s in INITIAL_SELLERS if s["slug"] == real_text("kappanboy"))
    if not conn.execute(real_text("SELECT 1 FROM crm_seller_accounts WHERE slug = 'kappanboy'")).fetchone():
        conn.execute(
            insert_sql,
            (
                kappanboy["slug"], kappanboy["name"], kappanboy["rep_id"], kappanboy["phone"],
                kappanboy["tg"], kappanboy["role"], LOCKED_PIN_HASH,
            ),
        )
    conn.execute("UPDATE crm_seller_accounts SET tg = '' WHERE tg LIKE '%_jb'")


def seed_month_targets(conn: sqlite3.Connection, month: Optional[str] = None) -> None:
    """Oyda birorta reja boʻlmasa, standart rejani yozadi; borini oʻzgartirmaydi."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS crm_sales_targets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            seller_name TEXT NOT NULL,
            month_str TEXT NOT NULL,
            target_revenue REAL NOT NULL,
            target_deals INTEGER NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(seller_name, month_str)
        );
        """
    )
    month = month or datetime.now().strftime("%Y-%m")
    if conn.execute("SELECT 1 FROM crm_sales_targets WHERE month_str = ?", (month,)).fetchone():
        return
    conn.executemany(
        "INSERT OR IGNORE INTO crm_sales_targets (seller_name, month_str, target_revenue, target_deals)"
        " VALUES (?, ?, ?, ?)",
        [(t["seller_name"], month, t["target_revenue"], t["target_deals"]) for t in DEFAULT_MONTHLY_TARGETS],
    )


def prepare(db_path: str = DB_PATH) -> None:
    """Ishga tushishda bir marta: roʻyxat va joriy oy rejasi."""
    os.makedirs(os.path.dirname(db_path) or ".", exist_ok=True)
    with closing(sqlite3.connect(db_path, timeout=10.0)) as conn:
        conn.row_factory = sqlite3.Row
        create_accounts_table(conn)
        seed_or_refresh_sellers(conn)
        seed_month_targets(conn)
        conn.commit()
