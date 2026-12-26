"""Tables in the CRM mirror. One seller account + chat + Telegram message id is one row, whatever is retried."""
from __future__ import annotations

import time

from . import KEEP_DAYS

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS seller_chat_accounts (
        connection TEXT PRIMARY KEY, seller INTEGER NOT NULL, active INTEGER NOT NULL, changed_at INTEGER NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS seller_chat_links (
        id INTEGER PRIMARY KEY AUTOINCREMENT, seller INTEGER NOT NULL, chat INTEGER NOT NULL,
        lead INTEGER NOT NULL, linked_by TEXT NOT NULL, linked_at INTEGER NOT NULL, UNIQUE(seller, chat))""",
    "CREATE INDEX IF NOT EXISTS seller_chat_links_lead ON seller_chat_links(lead)",
    """CREATE TABLE IF NOT EXISTS seller_chat_messages (
        seller INTEGER NOT NULL, chat INTEGER NOT NULL, message INTEGER NOT NULL, side TEXT NOT NULL,
        kind TEXT NOT NULL, text TEXT NOT NULL, at INTEGER NOT NULL, edited_at INTEGER NOT NULL,
        deleted INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(seller, chat, message))""",
    "CREATE INDEX IF NOT EXISTS seller_chat_messages_at ON seller_chat_messages(at)",
)
_ready: set[int] = set()


async def store():
    """The CRM mirror; its reads hold does not block an incoming message from being written."""
    from ..parallel import runtime

    result = await runtime.get_store(for_receipt=True)
    if id(result) not in _ready:
        for statement in SCHEMA:
            await result.sql(statement)
        await _expire(result)
        _ready.add(id(result))
    return result


async def _expire(db):
    await db.sql("DELETE FROM seller_chat_messages WHERE at<?", (int(time.time()) - KEEP_DAYS * 86400,))


async def _all(db, query, params=()):
    return [dict(row) for row in await db.sql(query, params)]


async def set_account(db, connection, seller, active):
    await db.sql(
        """INSERT INTO seller_chat_accounts VALUES (?,?,?,?) ON CONFLICT(connection)
           DO UPDATE SET seller=excluded.seller, active=excluded.active, changed_at=excluded.changed_at""",
        (connection, seller, int(active), int(time.time())))


async def account(db, connection):
    rows = await _all(db, "SELECT * FROM seller_chat_accounts WHERE connection=?", (connection,))
    return rows[0] if rows else None


async def link(db, seller, chat):
    rows = await _all(db, "SELECT * FROM seller_chat_links WHERE seller=? AND chat=?", (seller, chat))
    return rows[0] if rows else None


async def set_link(db, seller, chat, lead, linked_by):
    await db.sql(
        """INSERT INTO seller_chat_links (seller,chat,lead,linked_by,linked_at) VALUES (?,?,?,?,?)
           ON CONFLICT(seller,chat) DO UPDATE SET lead=excluded.lead, linked_by=excluded.linked_by,
           linked_at=excluded.linked_at""", (seller, chat, lead, linked_by, int(time.time())))


async def forget(db, seller, chat):
    """The chat turned out not to be a client's: its text goes first, then the link."""
    await db.sql("DELETE FROM seller_chat_messages WHERE seller=? AND chat=?", (seller, chat))
    await db.sql("DELETE FROM seller_chat_links WHERE seller=? AND chat=?", (seller, chat))


async def add(db, seller, chat, message, side, kind, text, at, edited_at):
    """A retry changes nothing, an older edit never replaces a newer one, a deleted message stays deleted."""
    await db.sql(
        """INSERT INTO seller_chat_messages (seller,chat,message,side,kind,text,at,edited_at) VALUES (?,?,?,?,?,?,?,?)
           ON CONFLICT(seller,chat,message) DO UPDATE SET text=excluded.text, kind=excluded.kind,
           edited_at=excluded.edited_at WHERE deleted=0 AND excluded.edited_at>edited_at""",
        (seller, chat, message, side, kind, text, at, edited_at))
    await _expire(db)


async def erase(db, seller, chat, messages):
    """Keep an empty marker, so a late retry of the original cannot bring the text back."""
    now = int(time.time())
    for message in messages:
        await db.sql(
            """INSERT INTO seller_chat_messages (seller,chat,message,side,kind,text,at,edited_at,deleted)
               VALUES (?,?,?,'','','',?,0,1) ON CONFLICT(seller,chat,message)
               DO UPDATE SET text='', kind='', deleted=1""", (seller, chat, message, now))


async def links_for(db, lead):
    return await _all(db, "SELECT * FROM seller_chat_links WHERE lead=? ORDER BY linked_at DESC", (lead,))


async def messages(db, seller, chat, page, size):
    """(newest page first in the list of pages, oldest message first inside it; is there more)."""
    rows = await _all(
        db, """SELECT message,side,kind,text,at FROM seller_chat_messages
               WHERE seller=? AND chat=? AND deleted=0 AND at>=? ORDER BY at DESC, message DESC LIMIT ? OFFSET ?""",
        (seller, chat, int(time.time()) - KEEP_DAYS * 86400, size + 1, (page - 1) * size))
    return rows[:size][::-1], len(rows) > size
