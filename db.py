"""SQLite storage for listings, events, RSVPs and group settings.

Set DB_PATH env var to store the database elsewhere (e.g. a cloud volume).
"""
import os
import sqlite3
from pathlib import Path

DB_PATH = Path(os.environ.get("DB_PATH", Path(__file__).parent / "tcgbot.db"))


def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with get_conn() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS settings (
                key   TEXT PRIMARY KEY,
                value TEXT
            );

            CREATE TABLE IF NOT EXISTS listings (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id       INTEGER NOT NULL,
                user_name     TEXT NOT NULL,
                kind          TEXT NOT NULL,          -- 'sell' or 'trade'
                card          TEXT NOT NULL,
                details       TEXT NOT NULL,
                price_or_want TEXT NOT NULL,          -- price for sell, wants for trade
                photo_file_id TEXT,
                status        TEXT NOT NULL DEFAULT 'open',  -- 'open', 'claimed' or 'closed'
                message_id    INTEGER,                       -- the bot's message (listing post or reply)
                source        TEXT NOT NULL DEFAULT 'bot',   -- 'bot' (DM flow) or 'member' (direct topic post)
                source_message_id INTEGER,                   -- the original post members reply to
                claimed_by    INTEGER,
                claimed_by_name TEXT,
                created_at    TEXT NOT NULL DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS events (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                title       TEXT NOT NULL,
                event_time  TEXT NOT NULL,            -- ISO 'YYYY-MM-DD HH:MM' local time
                end_time    TEXT,                     -- optional end, same format
                location    TEXT NOT NULL,
                description TEXT,
                created_by  INTEGER NOT NULL,
                status      TEXT NOT NULL DEFAULT 'active',  -- 'active' or 'cancelled'
                message_id  INTEGER
            );

            CREATE TABLE IF NOT EXISTS giveaways (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                prize      TEXT NOT NULL,
                created_by INTEGER NOT NULL,
                status     TEXT NOT NULL DEFAULT 'active',  -- 'active' or 'done'
                winner     TEXT,
                message_id INTEGER,
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS giveaway_entries (
                giveaway_id INTEGER NOT NULL,
                user_id     INTEGER NOT NULL,
                user_name   TEXT NOT NULL,
                PRIMARY KEY (giveaway_id, user_id)
            );

            CREATE TABLE IF NOT EXISTS reports (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                reporter_id   INTEGER NOT NULL,
                reporter_name TEXT NOT NULL,
                target_id     INTEGER,                -- NULL for free-text DM reports
                target_name   TEXT,
                reason        TEXT,
                message_id    INTEGER,                -- the reported group message, if any
                created_at    TEXT NOT NULL DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS rsvps (
                event_id  INTEGER NOT NULL,
                user_id   INTEGER NOT NULL,
                user_name TEXT NOT NULL,
                answer    TEXT NOT NULL,              -- 'going', 'maybe', 'no'
                PRIMARY KEY (event_id, user_id)
            );
            """
        )
        # migrations for databases created before these columns existed
        cols = [r["name"] for r in conn.execute("PRAGMA table_info(listings)")]
        for col, ddl in (
            ("source", "TEXT NOT NULL DEFAULT 'bot'"),
            ("source_message_id", "INTEGER"),
            ("claimed_by", "INTEGER"),
            ("claimed_by_name", "TEXT"),
        ):
            if col not in cols:
                conn.execute(f"ALTER TABLE listings ADD COLUMN {col} {ddl}")
        event_cols = [r["name"] for r in conn.execute("PRAGMA table_info(events)")]
        if "end_time" not in event_cols:
            conn.execute("ALTER TABLE events ADD COLUMN end_time TEXT")


# ---------- settings ----------

def get_setting(key: str, default=None):
    with get_conn() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(key: str, value):
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, str(value)),
        )


def get_group_id() -> int | None:
    val = get_setting("group_chat_id")
    return int(val) if val else None


# ---------- listings ----------

def add_listing(user_id, user_name, kind, card, details, price_or_want, photo_file_id,
                source="bot", source_message_id=None) -> int:
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO listings (user_id, user_name, kind, card, details, price_or_want, "
            "photo_file_id, source, source_message_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (user_id, user_name, kind, card, details, price_or_want, photo_file_id, source,
             source_message_id),
        )
        return cur.lastrowid


def set_listing_message(listing_id: int, message_id: int, source_message_id=None):
    with get_conn() as conn:
        conn.execute("UPDATE listings SET message_id = ? WHERE id = ?", (message_id, listing_id))
        if source_message_id is not None:
            conn.execute(
                "UPDATE listings SET source_message_id = ? WHERE id = ?",
                (source_message_id, listing_id),
            )


def listings_by_group_message(message_id: int):
    """All listings sharing one group post (multi-card posts create several rows)."""
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM listings WHERE message_id = ? ORDER BY id", (message_id,)
        ).fetchall()


def seconds_since_last_post(user_id: int, kind: str) -> float | None:
    """Seconds since the user's newest listing of this kind, or None if they have none."""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT (julianday('now') - julianday(MAX(created_at))) * 86400 AS elapsed "
            "FROM listings WHERE user_id = ? AND kind = ?",
            (user_id, kind),
        ).fetchone()
    return row["elapsed"] if row and row["elapsed"] is not None else None


def find_listing_by_message(message_id: int):
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM listings WHERE message_id = ? OR source_message_id = ?",
            (message_id, message_id),
        ).fetchone()


def claim_listing(listing_id: int, user_id: int, user_name: str) -> bool:
    """Atomically claims an open listing. Returns False if someone beat them to it."""
    with get_conn() as conn:
        cur = conn.execute(
            "UPDATE listings SET status = 'claimed', claimed_by = ?, claimed_by_name = ? "
            "WHERE id = ? AND status = 'open'",
            (user_id, user_name, listing_id),
        )
        return cur.rowcount > 0


def reopen_listing(listing_id: int) -> bool:
    with get_conn() as conn:
        cur = conn.execute(
            "UPDATE listings SET status = 'open', claimed_by = NULL, claimed_by_name = NULL "
            "WHERE id = ? AND status IN ('claimed', 'closed')",
            (listing_id,),
        )
        return cur.rowcount > 0


def claimed_by_user(user_id: int):
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM listings WHERE status = 'claimed' AND claimed_by = ? ORDER BY id",
            (user_id,),
        ).fetchall()


def get_listing(listing_id: int):
    with get_conn() as conn:
        return conn.execute("SELECT * FROM listings WHERE id = ?", (listing_id,)).fetchone()


def open_listings(limit=10):
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM listings WHERE status = 'open' ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()


def search_listings(term: str, limit=10):
    like = f"%{term}%"
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM listings WHERE status = 'open' AND (card LIKE ? OR details LIKE ?) "
            "ORDER BY id DESC LIMIT ?",
            (like, like, limit),
        ).fetchall()


def user_open_listings(user_id: int):
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM listings WHERE status IN ('open', 'claimed') AND user_id = ? "
            "ORDER BY id DESC",
            (user_id,),
        ).fetchall()


def close_listing(listing_id: int):
    with get_conn() as conn:
        conn.execute("UPDATE listings SET status = 'closed' WHERE id = ?", (listing_id,))


# ---------- reports ----------

def add_report(reporter_id, reporter_name, target_id, target_name, reason, message_id) -> int:
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO reports (reporter_id, reporter_name, target_id, target_name, "
            "reason, message_id) VALUES (?, ?, ?, ?, ?, ?)",
            (reporter_id, reporter_name, target_id, target_name, reason, message_id),
        )
        return cur.lastrowid


def seconds_since_last_report(user_id: int) -> float | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT (julianday('now') - julianday(MAX(created_at))) * 86400 AS elapsed "
            "FROM reports WHERE reporter_id = ?",
            (user_id,),
        ).fetchone()
    return row["elapsed"] if row and row["elapsed"] is not None else None


# ---------- events ----------

def add_event(title, event_time, location, description, created_by, end_time=None) -> int:
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO events (title, event_time, end_time, location, description, "
            "created_by) VALUES (?, ?, ?, ?, ?, ?)",
            (title, event_time, end_time, location, description, created_by),
        )
        return cur.lastrowid


def update_event_fields(event_id: int, **fields):
    """Updates whitelisted event columns; None values clear the column."""
    allowed = ("title", "event_time", "end_time", "location", "description")
    sets = {k: v for k, v in fields.items() if k in allowed}
    if not sets:
        return
    assignments = ", ".join(f"{k} = ?" for k in sets)
    with get_conn() as conn:
        conn.execute(
            f"UPDATE events SET {assignments} WHERE id = ?", (*sets.values(), event_id)
        )


def set_event_message(event_id: int, message_id: int):
    with get_conn() as conn:
        conn.execute("UPDATE events SET message_id = ? WHERE id = ?", (message_id, event_id))


def get_event(event_id: int):
    with get_conn() as conn:
        return conn.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()


def active_events():
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM events WHERE status = 'active' ORDER BY event_time"
        ).fetchall()


def cancel_event(event_id: int):
    with get_conn() as conn:
        conn.execute("UPDATE events SET status = 'cancelled' WHERE id = ?", (event_id,))


# ---------- giveaways ----------

def add_giveaway(prize: str, created_by: int) -> int:
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO giveaways (prize, created_by) VALUES (?, ?)", (prize, created_by)
        )
        return cur.lastrowid


def set_giveaway_message(giveaway_id: int, message_id: int):
    with get_conn() as conn:
        conn.execute(
            "UPDATE giveaways SET message_id = ? WHERE id = ?", (message_id, giveaway_id)
        )


def get_giveaway(giveaway_id: int):
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM giveaways WHERE id = ?", (giveaway_id,)
        ).fetchone()


def active_giveaways():
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM giveaways WHERE status = 'active' ORDER BY id"
        ).fetchall()


def finish_giveaway(giveaway_id: int, winner: str):
    with get_conn() as conn:
        conn.execute(
            "UPDATE giveaways SET status = 'done', winner = ? WHERE id = ?",
            (winner, giveaway_id),
        )


def add_giveaway_entry(giveaway_id: int, user_id: int, user_name: str) -> bool:
    """Returns False if the user already joined."""
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT OR IGNORE INTO giveaway_entries (giveaway_id, user_id, user_name) "
            "VALUES (?, ?, ?)",
            (giveaway_id, user_id, user_name),
        )
        return cur.rowcount > 0


def get_giveaway_entries(giveaway_id: int):
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM giveaway_entries WHERE giveaway_id = ?", (giveaway_id,)
        ).fetchall()


# ---------- RSVPs ----------

def set_rsvp(event_id: int, user_id: int, user_name: str, answer: str):
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO rsvps (event_id, user_id, user_name, answer) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(event_id, user_id) DO UPDATE SET answer = excluded.answer, "
            "user_name = excluded.user_name",
            (event_id, user_id, user_name, answer),
        )


def get_rsvps(event_id: int):
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM rsvps WHERE event_id = ? ORDER BY user_name", (event_id,)
        ).fetchall()
