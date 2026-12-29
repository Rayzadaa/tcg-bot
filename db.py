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

            CREATE TABLE IF NOT EXISTS invite_links (
                user_id    INTEGER PRIMARY KEY,      -- the member the link belongs to
                user_name  TEXT NOT NULL,
                link       TEXT NOT NULL UNIQUE,     -- bot-created, so map it back
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS invites (
                invitee_id   INTEGER PRIMARY KEY,     -- one credit per person, ever
                invitee_name TEXT NOT NULL,
                inviter_id   INTEGER NOT NULL,
                inviter_name TEXT NOT NULL,
                status       TEXT NOT NULL DEFAULT 'joined',  -- 'joined' or 'left'
                created_at   TEXT NOT NULL DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS offers (
                id             INTEGER PRIMARY KEY AUTOINCREMENT,
                listing_id     INTEGER NOT NULL,
                buyer_id       INTEGER NOT NULL,
                buyer_name     TEXT NOT NULL,
                amount         REAL NOT NULL,
                counter_amount REAL,
                status         TEXT NOT NULL DEFAULT 'pending',
                    -- pending, countered, accepted, declined, expired, withdrawn
                created_at     TEXT NOT NULL DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS sales (           -- scheduled claim sales
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                post_at         TEXT NOT NULL,           -- UTC 'YYYY-MM-DD HH:MM:SS'
                created_by      INTEGER NOT NULL,
                created_by_name TEXT NOT NULL,
                -- scheduled / held (missed its time) / posting / posted / cancelled
                status          TEXT NOT NULL DEFAULT 'scheduled',
                created_at      TEXT NOT NULL DEFAULT (datetime('now'))
            );
            CREATE TABLE IF NOT EXISTS sale_cards (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                sale_id    INTEGER NOT NULL,
                card       TEXT NOT NULL,
                details    TEXT NOT NULL,
                price      TEXT NOT NULL,
                photo      TEXT,   -- file ids, comma-separated: front,back
                status     TEXT NOT NULL DEFAULT 'pending',  -- pending/sending/posted/failed
                listing_id INTEGER
            );

            CREATE TABLE IF NOT EXISTS album_photos (    -- group messages of one album
                message_id INTEGER PRIMARY KEY,
                album      TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS addresses (
                user_id INTEGER PRIMARY KEY,
                text    TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS invoices (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id      INTEGER NOT NULL,
                user_name    TEXT NOT NULL,
                listing_ids  TEXT NOT NULL,             -- comma-separated listing ids
                subtotal     REAL NOT NULL,
                delivery     TEXT NOT NULL,
                delivery_fee REAL NOT NULL,
                total        REAL NOT NULL,
                status       TEXT NOT NULL DEFAULT 'unpaid',  -- unpaid/submitted/paid/cancelled
                tracking     TEXT,
                carrier      TEXT,
                reminded_at  TEXT,
                created_at   TEXT NOT NULL DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS deals (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                listing_id  INTEGER NOT NULL,
                seller_id   INTEGER NOT NULL,
                seller_name TEXT NOT NULL,
                buyer_id    INTEGER NOT NULL,
                buyer_name  TEXT NOT NULL,
                status      TEXT NOT NULL DEFAULT 'pending',  -- 'pending', 'confirmed', 'rejected'
                created_at  TEXT NOT NULL DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS wants (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id    INTEGER NOT NULL,
                user_name  TEXT NOT NULL,
                term       TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS bans (
                user_id    INTEGER PRIMARY KEY,
                user_name  TEXT NOT NULL,
                reason     TEXT,
                by_admin   INTEGER NOT NULL,
                by_name    TEXT,
                removed    INTEGER NOT NULL DEFAULT 0,   -- listings taken down
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS strikes (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id    INTEGER NOT NULL,
                user_name  TEXT NOT NULL,
                reason     TEXT,
                by_admin   INTEGER NOT NULL,
                by_name    TEXT,
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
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
            ("renewed_at", "TEXT"),  # listing expiry clock reset
            ("expire_warned", "INTEGER NOT NULL DEFAULT 0"),
            ("agreed_price", "REAL"),  # negotiated via an accepted offer
        ):
            if col not in cols:
                conn.execute(f"ALTER TABLE listings ADD COLUMN {col} {ddl}")
        if "shop" not in cols:
            # shop = admin claim-sales stock, paid via the invoice flow.
            # Backfill: until now only claim-sales items could be claimed, and
            # anonymous-admin listings (negative user_id) are always shop stock.
            conn.execute("ALTER TABLE listings ADD COLUMN shop INTEGER NOT NULL DEFAULT 0")
            conn.execute(
                "UPDATE listings SET shop = 1 WHERE claimed_by IS NOT NULL OR user_id < 0"
            )
        if "claimed_at" not in cols:
            # the 24-hour pay-or-release clock. Claims already open when this
            # arrives start their clock now, so nobody is released without warning
            conn.execute("ALTER TABLE listings ADD COLUMN claimed_at TEXT")
            conn.execute("ALTER TABLE listings ADD COLUMN claim_warned INTEGER NOT NULL DEFAULT 0")
            conn.execute(
                "UPDATE listings SET claimed_at = datetime('now') WHERE status = 'claimed'"
            )
        if "sold_at" not in cols:
            # sales made before this was recorded: use the paid invoice's date,
            # else when the deal was logged, claimed or listed
            conn.execute("ALTER TABLE listings ADD COLUMN sold_at TEXT")
            conn.execute(
                "UPDATE listings SET sold_at = COALESCE("
                "(SELECT MAX(i.created_at) FROM invoices i WHERE i.status = 'paid' "
                " AND i.user_id = listings.claimed_by "
                " AND ',' || i.listing_ids || ',' LIKE '%,' || listings.id || ',%'), "
                "(SELECT MAX(d.created_at) FROM deals d WHERE d.listing_id = listings.id "
                " AND d.buyer_id = listings.claimed_by), claimed_at, created_at) "
                "WHERE status = 'closed' AND claimed_by IS NOT NULL"
            )
        event_cols = [r["name"] for r in conn.execute("PRAGMA table_info(events)")]
        if "end_time" not in event_cols:
            conn.execute("ALTER TABLE events ADD COLUMN end_time TEXT")
        if "unpinned" not in event_cols:  # finished events get unpinned once
            conn.execute("ALTER TABLE events ADD COLUMN unpinned INTEGER NOT NULL DEFAULT 0")

        address_cols = [r["name"] for r in conn.execute("PRAGMA table_info(addresses)")]
        if "updated_at" not in address_cols:
            # the keep-for-N-months clock. Addresses already saved start it now,
            # so none is removed the moment this ships
            conn.execute("ALTER TABLE addresses ADD COLUMN updated_at TEXT")
            conn.execute("UPDATE addresses SET updated_at = datetime('now')")

        invoice_cols = [r["name"] for r in conn.execute("PRAGMA table_info(invoices)")]
        if "submitted_at" not in invoice_cols:  # throttles payment-proof re-sends
            conn.execute("ALTER TABLE invoices ADD COLUMN submitted_at TEXT")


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
                source="bot", source_message_id=None, shop=0) -> int:
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO listings (user_id, user_name, kind, card, details, price_or_want, "
            "photo_file_id, source, source_message_id, shop) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (user_id, user_name, kind, card, details, price_or_want, photo_file_id, source,
             source_message_id, shop),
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


def listings_by_message(message_id: int):
    """Every listing attached to a group message — a bundle post has several.
    Any photo of an album stands for its listing, not just the captioned one."""
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM listings WHERE message_id = ? OR source_message_id = ? "
            "OR source_message_id IN (SELECT o.message_id FROM album_photos o "
            "JOIN album_photos p ON p.album = o.album WHERE p.message_id = ?) "
            "ORDER BY id",
            (message_id, message_id, message_id),
        ).fetchall()


def find_listing_by_message(message_id: int):
    found = listings_by_message(message_id)
    return found[0] if found else None


def note_album(message_ids, album: str):
    with get_conn() as conn:
        conn.executemany(
            "INSERT OR REPLACE INTO album_photos (message_id, album) VALUES (?, ?)",
            [(m, album) for m in message_ids],
        )


def claim_listing(listing_id: int, user_id: int, user_name: str) -> bool:
    """Atomically claims an open listing. Returns False if someone beat them to it."""
    with get_conn() as conn:
        cur = conn.execute(
            "UPDATE listings SET status = 'claimed', claimed_by = ?, claimed_by_name = ?, "
            "claimed_at = datetime('now'), claim_warned = 0 "
            "WHERE id = ? AND status = 'open'",
            (user_id, user_name, listing_id),
        )
        return cur.rowcount > 0


def reopen_listing(listing_id: int) -> bool:
    """Puts a listing back on sale. The negotiated price is cleared with the
    claim — it belonged to that buyer's offer, not to the card."""
    with get_conn() as conn:
        cur = conn.execute(
            "UPDATE listings SET status = 'open', claimed_by = NULL, "
            "claimed_by_name = NULL, agreed_price = NULL, sold_at = NULL "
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


def shop_listings(limit=30):
    """Claim-sales stock still live — what the admin team can edit."""
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM listings WHERE status IN ('open', 'claimed') "
            "AND (shop = 1 OR user_id < 0) ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()


def invoices_with_listing(listing_id: int, statuses=("unpaid", "submitted")):
    """Invoices covering a listing — listing_ids is a comma-separated string."""
    marks = ", ".join("?" for _ in statuses)
    with get_conn() as conn:
        rows = conn.execute(
            f"SELECT * FROM invoices WHERE status IN ({marks})", tuple(statuses)
        ).fetchall()
    return [r for r in rows
            if str(listing_id) in (r["listing_ids"] or "").split(",")]


def user_open_listings(user_id: int):
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM listings WHERE status IN ('open', 'claimed') AND user_id = ? "
            "ORDER BY id DESC",
            (user_id,),
        ).fetchall()


def close_listing(listing_id: int):
    with get_conn() as conn:
        conn.execute(  # closing a claimed card is what completes a sale
            "UPDATE listings SET sold_at = CASE WHEN status = 'claimed' "
            "THEN datetime('now') ELSE sold_at END, status = 'closed' WHERE id = ?",
            (listing_id,),
        )


def sold_shop_cards(start=None, end=None):
    """Claim-sale cards sold to a buyer in [start, end), oldest first."""
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM listings WHERE status = 'closed' AND claimed_by IS NOT NULL "
            "AND (shop = 1 OR user_id < 0) AND (? IS NULL OR sold_at >= ?) "
            "AND (? IS NULL OR sold_at < ?) ORDER BY sold_at, id",
            (start, start, end, end),
        ).fetchall()


# ---------- scheduled claim sales ----------

def add_sale(post_at: str, created_by: int, created_by_name: str, cards) -> int:
    with get_conn() as conn:
        sale_id = conn.execute(
            "INSERT INTO sales (post_at, created_by, created_by_name) VALUES (?, ?, ?)",
            (post_at, created_by, created_by_name),
        ).lastrowid
        conn.executemany(
            "INSERT INTO sale_cards (sale_id, card, details, price, photo) "
            "VALUES (?, ?, ?, ?, ?)",
            [(sale_id, c["card"], c["details"], c["price"], c["photo"]) for c in cards],
        )
    return sale_id


def get_sale(sale_id: int):
    with get_conn() as conn:
        return conn.execute("SELECT * FROM sales WHERE id = ?", (sale_id,)).fetchone()


def queued_sales():
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM sales WHERE status IN ('scheduled', 'held', 'posting') "
            "ORDER BY post_at"
        ).fetchall()


def sales_with_status(status: str):
    with get_conn() as conn:
        return conn.execute("SELECT * FROM sales WHERE status = ?", (status,)).fetchall()


def due_sales():
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM sales WHERE status = 'scheduled' AND post_at <= datetime('now') "
            "ORDER BY post_at"
        ).fetchall()


def set_sale_status(sale_id: int, status: str, only_from) -> bool:
    """Atomic, so a sale can't be started twice or cancelled after it's out."""
    marks = ", ".join("?" for _ in only_from)
    with get_conn() as conn:
        return conn.execute(
            f"UPDATE sales SET status = ? WHERE id = ? AND status IN ({marks})",
            (status, sale_id, *only_from),
        ).rowcount > 0


def move_sale(sale_id: int, post_at: str) -> bool:
    with get_conn() as conn:
        return conn.execute(
            "UPDATE sales SET post_at = ?, status = 'scheduled' WHERE id = ? "
            "AND status IN ('scheduled', 'held', 'cancelled')",
            (post_at, sale_id),
        ).rowcount > 0


def sale_cards(sale_id: int, statuses):
    marks = ", ".join("?" for _ in statuses)
    with get_conn() as conn:
        return conn.execute(
            f"SELECT * FROM sale_cards WHERE sale_id = ? AND status IN ({marks}) ORDER BY id",
            (sale_id, *statuses),
        ).fetchall()


def take_sale_card(card_id: int) -> bool:
    """Marks a card as going out. False if it already has been — never twice."""
    with get_conn() as conn:
        return conn.execute(
            "UPDATE sale_cards SET status = 'sending' WHERE id = ? AND status = 'pending'",
            (card_id,),
        ).rowcount > 0


def set_sale_card(card_id: int, status: str, listing_id: int):
    with get_conn() as conn:
        conn.execute("UPDATE sale_cards SET status = ?, listing_id = ? WHERE id = ?",
                     (status, listing_id, card_id))


def fail_unfinished_cards(sale_id: int):
    """After a crash mid-sale: a card caught between 'sending' and 'posted' may or
    may not be in the topic. Unless its message is on record, take it off sale
    and report it, rather than risk posting the same card twice."""
    for card in sale_cards(sale_id, ("sending",)):
        listing = get_listing(card["listing_id"]) if card["listing_id"] else None
        if listing is not None and listing["message_id"]:
            set_sale_card(card["id"], "posted", card["listing_id"])
            continue
        if listing is not None:
            remove_listing(listing["id"])
        set_sale_card(card["id"], "failed", card["listing_id"])


def remove_listing(listing_id: int):
    with get_conn() as conn:
        conn.execute("UPDATE listings SET status = 'removed' WHERE id = ?", (listing_id,))


# ---------- claim-sales pay-or-release clock ----------

_CLAIM_AGE = "(julianday('now') - julianday(claimed_at)) * 24"  # hours

# shop stock only (member-to-member deals don't go through invoices), and a
# claim is safe once its buyer has sent payment proof (or it's been approved)
_UNPAID_SHOP_CLAIM = (
    "status = 'claimed' AND claimed_at IS NOT NULL AND (shop = 1 OR user_id < 0) "
    "AND NOT EXISTS (SELECT 1 FROM invoices i WHERE i.user_id = listings.claimed_by "
    "AND i.status IN ('submitted', 'paid') "
    "AND ',' || i.listing_ids || ',' LIKE '%,' || listings.id || ',%')"
)


def claims_needing_pay_reminder(hours: float, warn_before: float):
    with get_conn() as conn:
        return conn.execute(
            f"SELECT * FROM listings WHERE {_UNPAID_SHOP_CLAIM} AND claim_warned = 0 "
            f"AND {_CLAIM_AGE} >= ? AND {_CLAIM_AGE} < ?",
            (hours - warn_before, hours),
        ).fetchall()


def mark_claim_warned(listing_id: int):
    with get_conn() as conn:
        conn.execute("UPDATE listings SET claim_warned = 1 WHERE id = ?", (listing_id,))


def stale_unpaid_claims(hours: float):
    with get_conn() as conn:
        return conn.execute(
            f"SELECT * FROM listings WHERE {_UNPAID_SHOP_CLAIM} AND {_CLAIM_AGE} >= ?",
            (hours,),
        ).fetchall()


def release_unpaid_claim(listing_id: int, buyer_id: int, hours: float) -> list:
    """Puts a stale unpaid claim back on sale and cancels the buyer's unpaid
    invoices that covered it, in one transaction. The protection is checked
    again inside the UPDATE, so payment proof sent at the last second wins.
    Returns the cancelled invoice ids, or None if nothing was released."""
    with get_conn() as conn:
        cur = conn.execute(
            f"UPDATE listings SET status = 'open', claimed_by = NULL, "
            f"claimed_by_name = NULL, agreed_price = NULL, claimed_at = NULL, "
            f"claim_warned = 0 WHERE id = ? AND claimed_by = ? AND {_UNPAID_SHOP_CLAIM} "
            f"AND {_CLAIM_AGE} >= ?",
            (listing_id, buyer_id, hours),
        )
        if cur.rowcount == 0:
            return None
        rows = conn.execute(
            "SELECT id FROM invoices WHERE user_id = ? AND status = 'unpaid' "
            "AND ',' || listing_ids || ',' LIKE ?",
            (buyer_id, f"%,{listing_id},%"),
        ).fetchall()
        ids = [r["id"] for r in rows]
        for inv_id in ids:
            conn.execute("UPDATE invoices SET status = 'cancelled' WHERE id = ? "
                         "AND status = 'unpaid'", (inv_id,))
    return ids


def restart_claim_clock(invoice) -> None:
    """A rejected payment screenshot: the buyer gets a fresh 24 hours to fix it."""
    ids = [int(x) for x in (invoice["listing_ids"] or "").split(",") if x.strip().isdigit()]
    if not ids:
        return
    holes = ",".join("?" * len(ids))
    with get_conn() as conn:
        conn.execute(
            f"UPDATE listings SET claimed_at = datetime('now'), claim_warned = 0 "
            f"WHERE id IN ({holes}) AND status = 'claimed' AND claimed_by = ?",
            (*ids, invoice["user_id"]),
        )


# ---------- listing expiry ----------

_AGE = "julianday('now') - julianday(COALESCE(renewed_at, created_at))"


def listings_needing_expiry_warning(days: int):
    """Open member listings inside the final day before expiry, not yet warned.
    Bounded above so a long-stale listing isn't warned and expired in one run.
    Claim-sales stock (shop = 1) never expires — the admin team curates it."""
    with get_conn() as conn:
        return conn.execute(
            f"SELECT * FROM listings WHERE status = 'open' AND user_id > 0 AND shop = 0 "
            f"AND expire_warned = 0 AND {_AGE} >= ? AND {_AGE} < ?",
            (days - 1, days),
        ).fetchall()


def listings_to_expire(days: int):
    with get_conn() as conn:
        return conn.execute(
            f"SELECT * FROM listings WHERE status = 'open' AND user_id > 0 AND shop = 0 "
            f"AND {_AGE} >= ?",
            (days,),
        ).fetchall()


def mark_expire_warned(listing_id: int):
    with get_conn() as conn:
        conn.execute("UPDATE listings SET expire_warned = 1 WHERE id = ?", (listing_id,))


def renew_listing(listing_id: int):
    with get_conn() as conn:
        conn.execute(
            "UPDATE listings SET renewed_at = datetime('now'), expire_warned = 0 "
            "WHERE id = ? AND status = 'open'",
            (listing_id,),
        )


def listings_since(days: int):
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM listings WHERE user_id > 0 "
            "AND julianday('now') - julianday(created_at) <= ? ORDER BY id DESC",
            (days,),
        ).fetchall()


# ---------- invite tracking ----------

def now_utc() -> str:
    """Current time in the same format the tables' created_at defaults use."""
    with get_conn() as conn:
        return conn.execute("SELECT datetime('now') AS t").fetchone()["t"]


def _season_clause(season_start) -> tuple[str, tuple]:
    return (" AND created_at >= ?", (season_start,)) if season_start else ("", ())


def save_invite_link(user_id: int, user_name: str, link: str):
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO invite_links (user_id, user_name, link) VALUES (?, ?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET link = excluded.link, "
            "user_name = excluded.user_name, created_at = datetime('now')",
            (user_id, user_name, link),
        )


def get_invite_link(user_id: int):
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM invite_links WHERE user_id = ?", (user_id,)
        ).fetchone()


def seconds_since_link_created(user_id: int) -> float | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT (julianday('now') - julianday(created_at)) * 86400 AS elapsed "
            "FROM invite_links WHERE user_id = ?",
            (user_id,),
        ).fetchone()
    return row["elapsed"] if row and row["elapsed"] is not None else None


def invite_link_owner(link: str):
    """Which member a bot-created invite link belongs to."""
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM invite_links WHERE link = ?", (link,)
        ).fetchone()


def add_invite(invitee_id, invitee_name, inviter_id, inviter_name) -> bool:
    """Credits an inviter. False if this person was already credited to someone."""
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT OR IGNORE INTO invites (invitee_id, invitee_name, inviter_id, "
            "inviter_name) VALUES (?, ?, ?, ?)",
            (invitee_id, invitee_name, inviter_id, inviter_name),
        )
        return cur.rowcount > 0


def set_invite_status(invitee_id: int, status: str):
    """A member who leaves stops counting, so add-and-remove can't farm points."""
    with get_conn() as conn:
        conn.execute(
            "UPDATE invites SET status = ? WHERE invitee_id = ?", (status, invitee_id)
        )


def invite_count(user_id: int, season_start=None) -> int:
    where, params = _season_clause(season_start)
    with get_conn() as conn:
        return conn.execute(
            "SELECT COUNT(*) AS n FROM invites WHERE inviter_id = ? "
            "AND status = 'joined'" + where,
            (user_id, *params),
        ).fetchone()["n"]


def invite_leaderboard(limit=10, season_start=None):
    where, params = _season_clause(season_start)
    with get_conn() as conn:
        return conn.execute(
            "SELECT inviter_id, MAX(inviter_name) AS inviter_name, COUNT(*) AS n "
            "FROM invites WHERE status = 'joined'" + where +
            " GROUP BY inviter_id ORDER BY n DESC, MIN(created_at) ASC LIMIT ?",
            (*params, limit),
        ).fetchall()


def invite_rank(user_id: int, season_start=None) -> int | None:
    """1-based position on the leaderboard, or None if they have no invites."""
    rows = invite_leaderboard(limit=1000, season_start=season_start)
    for i, r in enumerate(rows, start=1):
        if r["inviter_id"] == user_id:
            return i
    return None


# ---------- shop: addresses & invoices ----------

def save_address(user_id: int, text: str):
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO addresses (user_id, text, updated_at) VALUES (?, ?, datetime('now')) "
            "ON CONFLICT(user_id) DO UPDATE SET text = excluded.text, "
            "updated_at = datetime('now')",
            (user_id, text),
        )


# an order that still needs the buyer's address: not yet paid for, or paid in
# the last 30 days with no tracking number (meetups never get one)
_NEEDS_ADDRESS = (
    "user_id = ? AND (status IN ('unpaid', 'submitted') OR (status = 'paid' "
    "AND tracking IS NULL AND julianday('now') - julianday(created_at) <= 30))"
)


def orders_needing_address(user_id: int):
    with get_conn() as conn:
        return conn.execute(
            f"SELECT * FROM invoices WHERE {_NEEDS_ADDRESS} ORDER BY id", (user_id,)
        ).fetchall()


def delete_address(user_id: int) -> bool:
    with get_conn() as conn:
        return conn.execute(
            "DELETE FROM addresses WHERE user_id = ?", (user_id,)
        ).rowcount > 0


def purge_stale_addresses(months: int) -> int:
    """Deletes addresses nobody has needed for `months`: not saved or changed,
    no invoice, in that time — and nothing open or claimed right now."""
    days = months * 30.44
    with get_conn() as conn:
        return conn.execute(
            "DELETE FROM addresses WHERE julianday('now') - "
            "julianday(COALESCE(updated_at, datetime('now'))) > ? "
            "AND NOT EXISTS (SELECT 1 FROM invoices i WHERE i.user_id = addresses.user_id "
            "AND (i.status IN ('unpaid', 'submitted') "
            "OR julianday('now') - julianday(i.created_at) <= ?)) "
            "AND NOT EXISTS (SELECT 1 FROM listings l WHERE l.claimed_by = addresses.user_id "
            "AND l.status = 'claimed')",
            (days, days),
        ).rowcount


def get_address(user_id: int) -> str | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT text FROM addresses WHERE user_id = ?", (user_id,)
        ).fetchone()
    return row["text"] if row else None


def unpaid_claims(user_id: int):
    """The member's cart: SHOP listings they claimed that aren't paid yet.
    (Member-to-member deals are settled directly, outside the invoice flow.)"""
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM listings WHERE status = 'claimed' AND claimed_by = ? "
            "AND (shop = 1 OR user_id < 0) ORDER BY id",
            (user_id,),
        ).fetchall()


def update_listing_fields(listing_id: int, **fields):
    """Updates whitelisted listing columns (member edits)."""
    allowed = ("card", "details", "price_or_want")
    sets = {k: v for k, v in fields.items() if k in allowed}
    if not sets:
        return
    assignments = ", ".join(f"{k} = ?" for k in sets)
    with get_conn() as conn:
        conn.execute(
            f"UPDATE listings SET {assignments} WHERE id = ?",
            (*sets.values(), listing_id),
        )


def set_agreed_price(listing_id: int, amount: float):
    with get_conn() as conn:
        conn.execute(
            "UPDATE listings SET agreed_price = ? WHERE id = ?", (amount, listing_id)
        )


# ---------- offers ----------

def add_offer(listing_id, buyer_id, buyer_name, amount) -> int:
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO offers (listing_id, buyer_id, buyer_name, amount) "
            "VALUES (?, ?, ?, ?)",
            (listing_id, buyer_id, buyer_name, amount),
        )
        return cur.lastrowid


def get_offer(offer_id: int):
    with get_conn() as conn:
        return conn.execute("SELECT * FROM offers WHERE id = ?", (offer_id,)).fetchone()


def pending_offer(listing_id: int, buyer_id: int):
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM offers WHERE listing_id = ? AND buyer_id = ? "
            "AND status IN ('pending', 'countered')",
            (listing_id, buyer_id),
        ).fetchone()


def set_offer_status(offer_id: int, status: str,
                     only_from=("pending", "countered")) -> bool:
    with get_conn() as conn:
        marks = ", ".join("?" for _ in only_from)
        cur = conn.execute(
            f"UPDATE offers SET status = ? WHERE id = ? AND status IN ({marks})",
            (status, offer_id, *only_from),
        )
        return cur.rowcount > 0


def set_offer_counter(offer_id: int, amount: float) -> bool:
    with get_conn() as conn:
        cur = conn.execute(
            "UPDATE offers SET counter_amount = ?, status = 'countered' "
            "WHERE id = ? AND status = 'pending'",
            (amount, offer_id),
        )
        return cur.rowcount > 0


def live_offers(limit=20):
    """Offers still awaiting a response, newest first."""
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM offers WHERE status IN ('pending', 'countered') "
            "ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()


def seconds_since_last_offer(buyer_id: int) -> float | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT (julianday('now') - julianday(MAX(created_at))) * 86400 AS elapsed "
            "FROM offers WHERE buyer_id = ?",
            (buyer_id,),
        ).fetchone()
    return row["elapsed"] if row and row["elapsed"] is not None else None


def add_invoice(user_id, user_name, listing_ids, subtotal, delivery, delivery_fee,
                total) -> int:
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO invoices (user_id, user_name, listing_ids, subtotal, delivery, "
            "delivery_fee, total) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (user_id, user_name, listing_ids, subtotal, delivery, delivery_fee, total),
        )
        return cur.lastrowid


def get_invoice(invoice_id: int):
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM invoices WHERE id = ?", (invoice_id,)
        ).fetchone()


def open_invoice(user_id: int):
    """The member's current invoice awaiting payment or approval."""
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM invoices WHERE user_id = ? AND status IN ('unpaid', 'submitted') "
            "ORDER BY id DESC LIMIT 1",
            (user_id,),
        ).fetchone()


def set_invoice_status(invoice_id: int, status: str, only_from=("unpaid", "submitted")) -> bool:
    with get_conn() as conn:
        marks = ", ".join("?" for _ in only_from)
        cur = conn.execute(
            f"UPDATE invoices SET status = ? WHERE id = ? AND status IN ({marks})",
            (status, invoice_id, *only_from),
        )
        return cur.rowcount > 0


def seconds_since_submitted(invoice_id: int) -> float | None:
    """How long ago the buyer last sent a payment screenshot for this invoice."""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT (julianday('now') - julianday(submitted_at)) * 86400 AS elapsed "
            "FROM invoices WHERE id = ?",
            (invoice_id,),
        ).fetchone()
    return row["elapsed"] if row and row["elapsed"] is not None else None


def recently_cancelled_invoice(user_id: int, days: int = 14):
    """The member's latest cancelled invoice from the last couple of weeks —
    a screenshot arriving for it is most likely money sent after the claim ran
    out (or after an admin changed the card), not a random photo."""
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM invoices WHERE user_id = ? AND status = 'cancelled' "
            "AND julianday('now') - julianday(created_at) <= ? ORDER BY id DESC LIMIT 1",
            (user_id, days),
        ).fetchone()


def touch_invoice_submitted(invoice_id: int):
    with get_conn() as conn:
        conn.execute(
            "UPDATE invoices SET submitted_at = datetime('now') WHERE id = ?", (invoice_id,)
        )


def set_invoice_tracking(invoice_id: int, tracking: str, carrier: str):
    with get_conn() as conn:
        conn.execute(
            "UPDATE invoices SET tracking = ?, carrier = ? WHERE id = ?",
            (tracking, carrier, invoice_id),
        )


def user_invoices(user_id: int, status: str = "paid", limit=10):
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM invoices WHERE user_id = ? AND status = ? ORDER BY id DESC LIMIT ?",
            (user_id, status, limit),
        ).fetchall()


def recent_invoices(limit=10):
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM invoices WHERE status != 'cancelled' ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()


def invoices_needing_reminder():
    """Unpaid invoices older than a day, not reminded in the last 2 days."""
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM invoices WHERE status = 'unpaid' "
            "AND julianday('now') - julianday(created_at) >= 1 "
            "AND (reminded_at IS NULL OR julianday('now') - julianday(reminded_at) >= 2)"
        ).fetchall()


def touch_invoice_reminder(invoice_id: int):
    with get_conn() as conn:
        conn.execute(
            "UPDATE invoices SET reminded_at = datetime('now') WHERE id = ?", (invoice_id,)
        )


# ---------- deals (reputation) ----------

def add_deal(listing_id, seller_id, seller_name, buyer_id, buyer_name,
             status="pending") -> int:
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO deals (listing_id, seller_id, seller_name, buyer_id, "
            "buyer_name, status) VALUES (?, ?, ?, ?, ?, ?)",
            (listing_id, seller_id, seller_name, buyer_id, buyer_name, status),
        )
        return cur.lastrowid


def get_deal(deal_id: int):
    with get_conn() as conn:
        return conn.execute("SELECT * FROM deals WHERE id = ?", (deal_id,)).fetchone()


def set_deal_status(deal_id: int, status: str) -> bool:
    """Only moves deals out of 'pending'; returns False if already resolved."""
    with get_conn() as conn:
        cur = conn.execute(
            "UPDATE deals SET status = ? WHERE id = ? AND status = 'pending'",
            (status, deal_id),
        )
        return cur.rowcount > 0


def deals_for_listing(listing_id: int):
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM deals WHERE listing_id = ? AND status != 'rejected'",
            (listing_id,),
        ).fetchall()


def confirmed_deals_count(user_id: int) -> int:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM deals WHERE status = 'confirmed' "
            "AND (seller_id = ? OR buyer_id = ?)",
            (user_id, user_id),
        ).fetchone()
    return row["n"]


# ---------- wants (wishlist) ----------

def add_want(user_id, user_name, term) -> int | None:
    """Returns the want id, or None if it's a duplicate or the user is at the cap."""
    with get_conn() as conn:
        dup = conn.execute(
            "SELECT 1 FROM wants WHERE user_id = ? AND lower(term) = lower(?)",
            (user_id, term),
        ).fetchone()
        count = conn.execute(
            "SELECT COUNT(*) AS n FROM wants WHERE user_id = ?", (user_id,)
        ).fetchone()["n"]
        if dup or count >= 10:
            return None
        cur = conn.execute(
            "INSERT INTO wants (user_id, user_name, term) VALUES (?, ?, ?)",
            (user_id, user_name, term),
        )
        return cur.lastrowid


def user_wants(user_id: int):
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM wants WHERE user_id = ? ORDER BY id", (user_id,)
        ).fetchall()


def remove_want(want_id: int, user_id: int) -> bool:
    with get_conn() as conn:
        cur = conn.execute(
            "DELETE FROM wants WHERE id = ? AND user_id = ?", (want_id, user_id)
        )
        return cur.rowcount > 0


def all_wants():
    with get_conn() as conn:
        return conn.execute("SELECT * FROM wants").fetchall()


# ---------- bans ----------

def add_ban(user_id, user_name, reason, by_admin, by_name, removed=0):
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO bans (user_id, user_name, reason, by_admin, by_name, removed) "
            "VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET reason = excluded.reason, "
            "by_admin = excluded.by_admin, by_name = excluded.by_name, "
            "removed = excluded.removed, created_at = datetime('now')",
            (user_id, user_name, reason, by_admin, by_name, removed),
        )


def is_banned(user_id: int) -> bool:
    with get_conn() as conn:
        return conn.execute(
            "SELECT 1 FROM bans WHERE user_id = ?", (user_id,)
        ).fetchone() is not None


def remove_ban(user_id: int) -> bool:
    with get_conn() as conn:
        return conn.execute("DELETE FROM bans WHERE user_id = ?", (user_id,)).rowcount > 0


def banned_list(limit=30):
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM bans ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()


def user_listings_all(user_id: int):
    """Every listing a member still has visible, whatever its state."""
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM listings WHERE user_id = ? AND status != 'removed' "
            "ORDER BY id DESC",
            (user_id,),
        ).fetchall()


def archive_member_listings() -> int:
    """Retiring member listings: every open member card leaves /search, /listings
    and the digest, and offers still waiting on them are withdrawn. Claimed ones
    are deals in progress, so they're left for the two members to finish."""
    with get_conn() as conn:
        ids = [r["id"] for r in conn.execute(
            "SELECT id FROM listings WHERE status = 'open' AND shop = 0 AND user_id > 0"
        ).fetchall()]
        if not ids:
            return 0
        holes = ",".join("?" * len(ids))
        conn.execute(f"UPDATE listings SET status = 'removed' WHERE id IN ({holes})", ids)
        conn.execute(
            f"UPDATE offers SET status = 'withdrawn' WHERE listing_id IN ({holes}) "
            f"AND status IN ('pending', 'countered')",
            ids,
        )
    return len(ids)


def paid_listing_ids(user_id: int) -> set:
    """Listings this member has already paid for — never put those back on sale."""
    paid = set()
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT listing_ids FROM invoices WHERE user_id = ? AND status = 'paid'",
            (user_id,),
        ).fetchall()
    for row in rows:
        for lid in (row["listing_ids"] or "").split(","):
            if lid.strip().isdigit():
                paid.add(int(lid))
    return paid


def purge_member_data(user_id: int) -> dict:
    """Takes a banned member's content out of circulation. Returns what changed.
    Deals and strikes are kept — they are the group's record, not their content."""
    counts = {}
    keep = paid_listing_ids(user_id)
    with get_conn() as conn:
        counts["listings"] = conn.execute(
            "UPDATE listings SET status = 'removed' WHERE user_id = ? "
            "AND status != 'removed'",
            (user_id,),
        ).rowcount
        # a card they paid for stays theirs — releasing it would let the shop
        # sell the same card twice and lose the trail to the money already taken
        holes = ",".join("?" * len(keep))
        counts["claims"] = conn.execute(
            "UPDATE listings SET status = 'open', claimed_by = NULL, "
            "claimed_by_name = NULL, agreed_price = NULL "
            "WHERE claimed_by = ? AND status = 'claimed'"
            + (f" AND id NOT IN ({holes})" if keep else ""),
            (user_id, *sorted(keep)),
        ).rowcount
        counts["paid_kept"] = conn.execute(
            "SELECT COUNT(*) AS n FROM listings WHERE claimed_by = ? "
            "AND status = 'claimed'",
            (user_id,),
        ).fetchone()["n"]
        counts["invoices"] = conn.execute(
            "UPDATE invoices SET status = 'cancelled' WHERE user_id = ? "
            "AND status IN ('unpaid', 'submitted')",
            (user_id,),
        ).rowcount
        counts["offers"] = conn.execute(
            "UPDATE offers SET status = 'withdrawn' WHERE buyer_id = ? "
            "AND status IN ('pending', 'countered')",
            (user_id,),
        ).rowcount
        counts["wants"] = conn.execute(
            "DELETE FROM wants WHERE user_id = ?", (user_id,)
        ).rowcount
        # their invite credits stop counting so a banned member can't win the contest
        counts["invites"] = conn.execute(
            "UPDATE invites SET status = 'void' WHERE inviter_id = ? "
            "AND status = 'joined'",
            (user_id,),
        ).rowcount
        conn.execute("DELETE FROM invite_links WHERE user_id = ?", (user_id,))
        # their shipping details go too — unless an order they've paid for
        # still has to be posted, in which case the admins need them
        owed = conn.execute(
            f"SELECT 1 FROM invoices WHERE {_NEEDS_ADDRESS}", (user_id,)
        ).fetchone()
        counts["address_kept"] = bool(owed) and conn.execute(
            "SELECT 1 FROM addresses WHERE user_id = ?", (user_id,)
        ).fetchone() is not None
        counts["address"] = 0 if owed else conn.execute(
            "DELETE FROM addresses WHERE user_id = ?", (user_id,)
        ).rowcount
    return counts


# ---------- strikes ----------

def add_strike(user_id, user_name, reason, by_admin, by_name) -> int:
    """Records a strike and returns the user's new total."""
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO strikes (user_id, user_name, reason, by_admin, by_name) "
            "VALUES (?, ?, ?, ?, ?)",
            (user_id, user_name, reason, by_admin, by_name),
        )
        return conn.execute(
            "SELECT COUNT(*) AS n FROM strikes WHERE user_id = ?", (user_id,)
        ).fetchone()["n"]


def strikes_count(user_id: int) -> int:
    with get_conn() as conn:
        return conn.execute(
            "SELECT COUNT(*) AS n FROM strikes WHERE user_id = ?", (user_id,)
        ).fetchone()["n"]


def remove_last_strike(user_id: int) -> int | None:
    """Deletes the newest strike; returns the new total, or None if there were none."""
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id FROM strikes WHERE user_id = ? ORDER BY id DESC LIMIT 1",
            (user_id,),
        ).fetchone()
        if row is None:
            return None
        conn.execute("DELETE FROM strikes WHERE id = ?", (row["id"],))
        return conn.execute(
            "SELECT COUNT(*) AS n FROM strikes WHERE user_id = ?", (user_id,)
        ).fetchone()["n"]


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


def events_still_pinned():
    """Events whose group post was pinned and hasn't been unpinned yet."""
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM events WHERE message_id IS NOT NULL AND unpinned = 0 "
            "ORDER BY event_time"
        ).fetchall()


def mark_event_unpinned(event_id: int, unpinned: bool = True):
    with get_conn() as conn:
        conn.execute("UPDATE events SET unpinned = ? WHERE id = ?",
                     (1 if unpinned else 0, event_id))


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
