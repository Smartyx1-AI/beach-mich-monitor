import sqlite3
from pathlib import Path

import config


def get_connection(db_path: str | None = None) -> sqlite3.Connection:
    path = Path(db_path or config.DB_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def init_db(db_path: str | None = None) -> None:
    with get_connection(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS events (
                event_id TEXT PRIMARY KEY,
                date TEXT NOT NULL,
                name TEXT NOT NULL,
                capacity TEXT NOT NULL,
                register_till TEXT NOT NULL,
                detail_url TEXT NOT NULL,
                first_seen_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS seen_events (
                event_id TEXT PRIMARY KEY,
                first_seen_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS registrations (
                event_id TEXT PRIMARY KEY,
                attempted_at TEXT NOT NULL,
                event_date TEXT NOT NULL,
                event_name TEXT NOT NULL,
                detail_url TEXT NOT NULL,
                status TEXT NOT NULL,
                message TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS checks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                checked_at TEXT NOT NULL,
                status TEXT NOT NULL,
                is_baseline INTEGER NOT NULL DEFAULT 0,
                events_count INTEGER NOT NULL DEFAULT 0,
                changes_count INTEGER NOT NULL DEFAULT 0,
                emails_sent INTEGER NOT NULL DEFAULT 0,
                error_message TEXT
            );

            CREATE TABLE IF NOT EXISTS changes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                check_id INTEGER REFERENCES checks(id),
                detected_at TEXT NOT NULL,
                change_type TEXT NOT NULL,
                event_id TEXT NOT NULL,
                event_date TEXT NOT NULL,
                event_name TEXT NOT NULL,
                details TEXT NOT NULL,
                detail_url TEXT NOT NULL,
                matched_alert INTEGER NOT NULL DEFAULT 0,
                email_sent INTEGER NOT NULL DEFAULT 0,
                email_error TEXT,
                registration_status TEXT,
                registration_message TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_changes_detected_at
                ON changes(detected_at DESC, id DESC);
            CREATE INDEX IF NOT EXISTS idx_checks_checked_at
                ON checks(checked_at DESC, id DESC);
            CREATE INDEX IF NOT EXISTS idx_registrations_attempted_at
                ON registrations(attempted_at DESC);
            """
        )

        # Safe migration for existing databases created before auto-registration
        existing_cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(changes)").fetchall()
        }
        if "registration_status" not in existing_cols:
            conn.execute("ALTER TABLE changes ADD COLUMN registration_status TEXT")
        if "registration_message" not in existing_cols:
            conn.execute("ALTER TABLE changes ADD COLUMN registration_message TEXT")

        # Backfill seen_events from existing events and historical changes so
        # previously seen trainings are never treated as newly appeared.
        conn.execute(
            """
            INSERT OR IGNORE INTO seen_events (event_id, first_seen_at)
            SELECT event_id, first_seen_at FROM events
            """
        )
        conn.execute(
            """
            INSERT OR IGNORE INTO seen_events (event_id, first_seen_at)
            SELECT event_id, MIN(detected_at) FROM changes GROUP BY event_id
            """
        )
