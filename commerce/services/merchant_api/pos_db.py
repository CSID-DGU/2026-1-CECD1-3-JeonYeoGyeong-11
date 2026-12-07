"""Restaurant POS tables in orders.sqlite (A-only, seller-local, no cross-role contract).

A table's open check is a ticket; its lines are what the guests ordered (sent to the kitchen
or not, served or not, voided after sending). The floor plan is the store's own: zones (hall,
rooms, terrace, 2nd floor), tables with the number the staff call them by, seats, shape and place
on a grid, plus fixtures (kitchen, counter, door) drawn for orientation. A ticket's table_no is the
table's stable id, so renaming or moving a table never touches past checks; the ticket also keeps
the name the table had when the check was opened, for receipts. Payments settle a ticket, possibly in several
parts (split bill). A day closing keeps the totals the owner saw when closing.

No table holds anything about who the buyer is: no member, phone number, points or consent
(D0036 and the 2026-11-17 meeting: the membership feature is removed). A store database made
before that is cleaned when it is opened (_purge_membership).
"""
from __future__ import annotations

import sqlite3
from typing import Any, Optional


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS pos_settings (
            seller_id TEXT PRIMARY KEY,
            tables INTEGER NOT NULL DEFAULT 12,
            open_hours TEXT
        );
        CREATE TABLE IF NOT EXISTS pos_tickets (
            seller_id TEXT NOT NULL,
            ticket_id TEXT NOT NULL,
            table_no INTEGER,
            kind TEXT NOT NULL CHECK (kind IN ('dine_in', 'takeout')),
            guests INTEGER NOT NULL DEFAULT 1,
            status TEXT NOT NULL CHECK (status IN ('open', 'paid', 'void', 'refunded')),
            opened_at TEXT NOT NULL,
            paid_at TEXT,
            receipt_no TEXT,
            discount_minor INTEGER NOT NULL DEFAULT 0,
            order_id TEXT,
            note TEXT,
            PRIMARY KEY (seller_id, ticket_id)
        );
        CREATE INDEX IF NOT EXISTS idx_pos_tickets_open ON pos_tickets(seller_id, status, table_no);
        CREATE INDEX IF NOT EXISTS idx_pos_tickets_paid ON pos_tickets(seller_id, paid_at);
        CREATE TABLE IF NOT EXISTS pos_lines (
            seller_id TEXT NOT NULL,
            ticket_id TEXT NOT NULL,
            line_id TEXT NOT NULL,
            item_id_local TEXT NOT NULL,
            title TEXT NOT NULL,
            unit_price INTEGER NOT NULL,
            quantity INTEGER NOT NULL CHECK (quantity > 0),
            memo TEXT,
            created_at TEXT NOT NULL,
            sent_at TEXT,
            served_at TEXT,
            voided_at TEXT,
            PRIMARY KEY (seller_id, ticket_id, line_id)
        );
        CREATE TABLE IF NOT EXISTS pos_payments (
            seller_id TEXT NOT NULL,
            payment_id TEXT NOT NULL,
            ticket_id TEXT NOT NULL,
            method TEXT NOT NULL CHECK (method IN ('card', 'cash', 'easy', 'transfer')),
            amount INTEGER NOT NULL CHECK (amount > 0),
            received INTEGER,
            change_due INTEGER,
            approval_no TEXT,
            paid_at TEXT NOT NULL,
            refunded_at TEXT,
            PRIMARY KEY (seller_id, payment_id)
        );
        CREATE INDEX IF NOT EXISTS idx_pos_payments_ticket ON pos_payments(seller_id, ticket_id);
        CREATE TABLE IF NOT EXISTS pos_item_options (
            seller_id TEXT NOT NULL,
            item_id_local TEXT NOT NULL,
            options_json TEXT NOT NULL,
            PRIMARY KEY (seller_id, item_id_local)
        );
        CREATE TABLE IF NOT EXISTS pos_floor (
            seller_id TEXT NOT NULL,
            item_no INTEGER NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('table', 'fixture')),
            zone TEXT NOT NULL,
            name TEXT NOT NULL,
            seats INTEGER NOT NULL DEFAULT 0,
            shape TEXT NOT NULL,
            x INTEGER NOT NULL,
            y INTEGER NOT NULL,
            w INTEGER NOT NULL,
            h INTEGER NOT NULL,
            active INTEGER NOT NULL DEFAULT 1,
            PRIMARY KEY (seller_id, item_no)
        );
        CREATE TABLE IF NOT EXISTS pos_closings (
            seller_id TEXT NOT NULL,
            business_date TEXT NOT NULL,
            closed_at TEXT NOT NULL,
            summary_json TEXT NOT NULL,
            PRIMARY KEY (seller_id, business_date)
        );
        """
    )
    # Columns added after the first POS release (an existing orders.sqlite gets them on start).
    _add_column(conn, "pos_settings", "zones", "TEXT")
    _add_column(conn, "pos_settings", "service_mode", "TEXT NOT NULL DEFAULT 'postpay'")
    _add_column(conn, "pos_settings", "takeout_enabled", "INTEGER NOT NULL DEFAULT 1")
    _add_column(conn, "pos_settings", "time_limit", "INTEGER NOT NULL DEFAULT 0")
    _add_column(conn, "pos_tickets", "table_name", "TEXT")
    _add_column(conn, "pos_tickets", "call_no", "INTEGER")
    # Each store runs its own way (D: 2026-10-14 meeting): a colour theme per account, a kiosk
    # for the counter-service stores, and which device took an order (POS or kiosk).
    _add_column(conn, "pos_settings", "theme", "TEXT NOT NULL DEFAULT 'olive'")
    _add_column(conn, "pos_settings", "kiosk_enabled", "INTEGER NOT NULL DEFAULT 0")
    _add_column(conn, "pos_tickets", "channel", "TEXT NOT NULL DEFAULT 'pos'")
    # What the store's PC learned from that day's records once the day was closed (the
    # closing is the store's end of a learning day).
    _add_column(conn, "pos_closings", "learning_json", "TEXT")
    _add_column(conn, "pos_lines", "options_json", "TEXT")  # the guest's option picks, as the kiosk sent them
    _purge_membership(conn)


def _add_column(conn: sqlite3.Connection, table: str, column: str, decl: str) -> None:
    if column not in {r[1] for r in conn.execute("PRAGMA table_info(%s)" % table)}:
        with conn:
            conn.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, column, decl))


def _purge_membership(conn: sqlite3.Connection) -> None:
    """Remove what the membership feature kept (a store database made before 2026-11-20): the
    member table (salted phone hashes, last four digits, points, consent), the link from each
    check to a member, the points columns and the per-store phone salt. The orders that checks
    made under a member id (`orders.customer_id_local = 'm-...'`) get the one-off id every check
    uses now (`guest-<ticket>`), so no screen or model call can group a person's orders again.
    Runs on every start and does nothing once they are gone.

    When anything was removed, the file is rewritten (VACUUM, then a WAL checkpoint that empties
    the -wal file): SQLite only moves dropped or overwritten pages to its free list, so without
    this the phone hashes, last four digits and old 'm-' ids would still be readable in the bytes
    of orders.sqlite (C review on !108). It runs once, on the first start after the update.

    Not rewritten: `purchase_events` and `outbox` rows, which keep the payload B already took
    under the member id (B rejects a redelivery whose body changed, DUPLICATE_EVENT; B's runtime
    turns such ids into one-off guest ids when it takes them, !109), and B's own ledger. A demo
    store is rebuilt from scratch instead (restaurant_dataset)."""
    purged = False
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'pos_members'").fetchone():
        with conn:
            conn.execute("DROP TABLE pos_members")
        purged = True
    if "order_id" in {r[1] for r in conn.execute("PRAGMA table_info(pos_tickets)")} and \
            conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'orders'").fetchone():
        with conn:
            # the check's own one-off id where the check is known (correlated subquery: any SQLite);
            # an order whose check never got its order_id (a settling that died half-way) takes
            # one made from the order id, so no 'm-' id is left at all
            changed = conn.execute(
                "UPDATE orders SET customer_id_local = 'guest-' || substr((SELECT t.ticket_id FROM pos_tickets t "
                "WHERE t.seller_id = orders.seller_id AND t.order_id = orders.order_id), 1, 16) "
                "WHERE customer_id_local LIKE 'm-%' AND EXISTS (SELECT 1 FROM pos_tickets t "
                "WHERE t.seller_id = orders.seller_id AND t.order_id = orders.order_id)").rowcount
            changed += conn.execute(
                "UPDATE orders SET customer_id_local = 'guest-' || substr(order_id, 1, 16) WHERE customer_id_local LIKE 'm-%'").rowcount
        purged = purged or changed > 0
    for table, column, blank in (("pos_tickets", "member_id", "NULL"), ("pos_tickets", "points_used", "0"),
                                 ("pos_tickets", "points_earned", "0"), ("pos_settings", "member_salt", "NULL"),
                                 ("pos_settings", "point_rate", "0")):
        if column not in {r[1] for r in conn.execute("PRAGMA table_info(%s)" % table)}:
            continue
        with conn:
            if sqlite3.sqlite_version_info >= (3, 35, 0):
                conn.execute("ALTER TABLE %s DROP COLUMN %s" % (table, column))
                purged = True
            else:  # an older SQLite cannot drop a column: empty it (the column stays, holding nothing),
                # and only a value that was really there makes this start rewrite the file
                purged = conn.execute("UPDATE %s SET %s = %s WHERE %s IS NOT %s" % (table, column, blank, column, blank)).rowcount > 0 or purged
    if purged:  # outside any transaction: the removed bytes must leave the file, not just the tables
        conn.execute("VACUUM")
        _checkpoint_truncate(conn)


def _checkpoint_truncate(conn: sqlite3.Connection, tries: int = 20, wait: float = 0.05) -> bool:
    """Empty the -wal file. Another connection holding a read snapshot makes the checkpoint
    return busy (no exception), and the removed bytes would stay in -wal until a later
    checkpoint; so try a few times, briefly (C review on !108). True when it went through."""
    import time
    for _ in range(tries):
        busy = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
        if not busy:
            return True
        time.sleep(wait)
    return False


def row(conn, sql: str, args: tuple) -> Optional[dict[str, Any]]:
    r = conn.execute(sql, args).fetchone()
    return dict(r) if r else None


def rows(conn, sql: str, args: tuple) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute(sql, args)]
