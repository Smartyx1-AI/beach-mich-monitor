from contextlib import contextmanager
from datetime import datetime
import fcntl
from pathlib import Path
import sys
import unicodedata
from zoneinfo import ZoneInfo

import config
import db
import mailer
import registrar
import scraper


def normalize_text(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value)
    without_accents = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return " ".join(without_accents.lower().split())


def matches_alert_rule(event_name: str, phrase: str | None = None) -> bool:
    target_phrase = phrase if phrase is not None else config.EMAIL_MATCH_PHRASE
    return normalize_text(target_phrase) in normalize_text(event_name)


def now_prague() -> datetime:
    return datetime.now(ZoneInfo(config.TIMEZONE_NAME))


def format_czech_dt(iso_str: str) -> str:
    dt = datetime.fromisoformat(iso_str)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ZoneInfo(config.TIMEZONE_NAME))
    else:
        dt = dt.astimezone(ZoneInfo(config.TIMEZONE_NAME))
    return dt.strftime("%d. %m. %Y %H:%M:%S")


@contextmanager
def check_lock(lock_path: str | None = None):
    path = Path(lock_path or config.LOCK_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def diff_events(
    old_map: dict[str, dict],
    new_events: list[scraper.TrainingEvent],
) -> list[dict]:
    new_map = {ev.event_id: ev for ev in new_events}
    changes: list[dict] = []

    for ev in new_events:
        if ev.event_id not in old_map:
            details = (
                f"Datum: {ev.date} | Kapacita: {ev.capacity} | "
                f"Registrovat do: {ev.register_till}"
            )
            changes.append(
                {
                    "change_type": "added",
                    "event_id": ev.event_id,
                    "event_date": ev.date,
                    "event_name": ev.name,
                    "details": details,
                    "detail_url": ev.detail_url,
                    "matched_alert": 1 if matches_alert_rule(ev.name) else 0,
                    "raw_event": {
                        "event_id": ev.event_id,
                        "date": ev.date,
                        "name": ev.name,
                        "capacity": ev.capacity,
                        "register_till": ev.register_till,
                        "detail_url": ev.detail_url,
                    },
                }
            )
        else:
            prev = old_map[ev.event_id]
            field_diffs: list[str] = []
            checks = [
                ("Datum", prev["date"], ev.date),
                ("Název", prev["name"], ev.name),
                ("Kapacita", prev["capacity"], ev.capacity),
                ("Registrovat do", prev["register_till"], ev.register_till),
            ]
            for label, old_val, new_val in checks:
                if old_val != new_val:
                    field_diffs.append(f"{label}: {old_val} → {new_val}")
            if field_diffs:
                changes.append(
                    {
                        "change_type": "modified",
                        "event_id": ev.event_id,
                        "event_date": ev.date,
                        "event_name": ev.name,
                        "details": "; ".join(field_diffs),
                        "detail_url": ev.detail_url,
                        "matched_alert": 0,
                        "raw_event": None,
                    }
                )

    for old_id, prev in old_map.items():
        if old_id not in new_map:
            details = (
                f"Odebráno ze seznamu (původně: {prev['date']}, "
                f"kapacita {prev['capacity']})"
            )
            changes.append(
                {
                    "change_type": "removed",
                    "event_id": old_id,
                    "event_date": prev["date"],
                    "event_name": prev["name"],
                    "details": details,
                    "detail_url": prev["detail_url"],
                    "matched_alert": 0,
                    "raw_event": None,
                }
            )

    return changes


def run_check(
    db_path: str | None = None,
    lock_path: str | None = None,
    events_override: list[scraper.TrainingEvent] | None = None,
    send_emails: bool = True,
    auto_register: bool | None = None,
) -> dict:
    db.init_db(db_path)
    checked_dt = now_prague()
    checked_iso = checked_dt.isoformat(timespec="seconds")

    should_auto_register = (
        config.AUTO_REGISTER_ENABLED if auto_register is None else auto_register
    )

    with check_lock(lock_path):
        try:
            fetched_events = (
                events_override
                if events_override is not None
                else scraper.fetch_events()
            )
        except Exception as exc:
            with db.get_connection(db_path) as conn:
                conn.execute(
                    """
                    INSERT INTO checks (
                        checked_at, status, is_baseline, events_count,
                        changes_count, emails_sent, error_message
                    )
                    VALUES (?, 'error', 0, 0, 0, 0, ?)
                    """,
                    (checked_iso, str(exc)),
                )
            return {
                "status": "error",
                "checked_at": checked_iso,
                "error": str(exc),
                "events_count": 0,
                "changes_count": 0,
                "emails_sent": 0,
                "registrations_ok": 0,
                "registrations_failed": 0,
                "is_baseline": False,
            }

        with db.get_connection(db_path) as conn:
            has_prior_ok = conn.execute(
                "SELECT 1 FROM checks WHERE status = 'ok' LIMIT 1"
            ).fetchone() is not None

            old_rows = conn.execute("SELECT * FROM events").fetchall()
            old_map = {row["event_id"]: dict(row) for row in old_rows}

            previously_seen_ids = {
                row["event_id"]
                for row in conn.execute("SELECT event_id FROM seen_events").fetchall()
            }
            previously_registered_ids = {
                row["event_id"]
                for row in conn.execute("SELECT event_id FROM registrations").fetchall()
            }

            is_baseline = not has_prior_ok
            changes = [] if is_baseline else diff_events(old_map, fetched_events)

            cur = conn.execute(
                """
                INSERT INTO checks (
                    checked_at, status, is_baseline, events_count,
                    changes_count, emails_sent, error_message
                )
                VALUES (?, 'ok', ?, ?, ?, 0, NULL)
                """,
                (
                    checked_iso,
                    1 if is_baseline else 0,
                    len(fetched_events),
                    len(changes),
                ),
            )
            check_id = cur.lastrowid

            # Replace current snapshot while preserving first_seen_at for existing events
            conn.execute("DELETE FROM events")
            for ev in fetched_events:
                first_seen = (
                    old_map[ev.event_id]["first_seen_at"]
                    if ev.event_id in old_map
                    else checked_iso
                )
                conn.execute(
                    """
                    INSERT INTO events (
                        event_id, date, name, capacity, register_till,
                        detail_url, first_seen_at, last_seen_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        ev.event_id,
                        ev.date,
                        ev.name,
                        ev.capacity,
                        ev.register_till,
                        ev.detail_url,
                        first_seen,
                        checked_iso,
                    ),
                )
                conn.execute(
                    """
                    INSERT OR IGNORE INTO seen_events (event_id, first_seen_at)
                    VALUES (?, ?)
                    """,
                    (ev.event_id, first_seen),
                )

            matched_items: list[tuple[int, dict, bool]] = []

            for ch in changes:
                ch_cur = conn.execute(
                    """
                    INSERT INTO changes (
                        check_id, detected_at, change_type, event_id,
                        event_date, event_name, details, detail_url,
                        matched_alert, email_sent, email_error,
                        registration_status, registration_message
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, NULL, NULL, NULL)
                    """,
                    (
                        check_id,
                        checked_iso,
                        ch["change_type"],
                        ch["event_id"],
                        ch["event_date"],
                        ch["event_name"],
                        ch["details"],
                        ch["detail_url"],
                        ch["matched_alert"],
                    ),
                )
                if ch["matched_alert"] and ch["raw_event"] is not None:
                    is_brand_new = (
                        ch["event_id"] not in previously_seen_ids
                        and ch["event_id"] not in previously_registered_ids
                    )
                    matched_items.append((ch_cur.lastrowid, ch["raw_event"], is_brand_new))

        # Auto-register ONLY for genuinely brand-new PÁTEČNÍ VOLNÁ HRA events
        # that have NEVER been seen or registered before.
        registrations_ok = 0
        registrations_failed = 0

        if matched_items and should_auto_register:
            for change_row_id, ev_dict, is_brand_new in matched_items:
                if not is_brand_new:
                    reg_status = "skipped_seen"
                    reg_message = (
                        "Trénink už byl dříve evidován – automatická registrace "
                        "přeskočena (ochrana proti znovupřihlášení po odhlášení)."
                    )
                else:
                    res = registrar.register_for_event(detail_url=ev_dict["detail_url"])
                    reg_status = res.status
                    reg_message = res.message
                    if reg_status == "registered":
                        registrations_ok += 1
                    elif reg_status == "failed":
                        registrations_failed += 1

                    with db.get_connection(db_path) as conn:
                        conn.execute(
                            """
                            INSERT OR IGNORE INTO registrations (
                                event_id, attempted_at, event_date, event_name,
                                detail_url, status, message
                            )
                            VALUES (?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                ev_dict["event_id"],
                                checked_iso,
                                ev_dict["date"],
                                ev_dict["name"],
                                ev_dict["detail_url"],
                                reg_status,
                                reg_message,
                            ),
                        )

                ev_dict["registration_status"] = reg_status
                ev_dict["registration_message"] = reg_message
                with db.get_connection(db_path) as conn:
                    conn.execute(
                        """
                        UPDATE changes
                        SET registration_status = ?, registration_message = ?
                        WHERE id = ?
                        """,
                        (reg_status, reg_message, change_row_id),
                    )

        emails_sent = 0
        email_error = None
        if matched_items and send_emails:
            matched_events_for_email = [ev_dict for _, ev_dict, _ in matched_items]
            ok, err = mailer.send_added_alert_email(
                matched_events=matched_events_for_email,
                detected_at_display=format_czech_dt(checked_iso),
            )
            email_status = 1 if ok else -1
            if ok:
                emails_sent = 1
            else:
                email_error = err

            with db.get_connection(db_path) as conn:
                conn.execute(
                    "UPDATE checks SET emails_sent = ? WHERE id = ?",
                    (emails_sent, check_id),
                )
                for change_row_id, _, _ in matched_items:
                    conn.execute(
                        "UPDATE changes SET email_sent = ?, email_error = ? WHERE id = ?",
                        (email_status, err, change_row_id),
                    )

        return {
            "status": "ok",
            "checked_at": checked_iso,
            "events_count": len(fetched_events),
            "changes_count": len(changes),
            "matched_alert_count": len(matched_items),
            "registrations_ok": registrations_ok,
            "registrations_failed": registrations_failed,
            "emails_sent": emails_sent,
            "email_error": email_error,
            "is_baseline": is_baseline,
        }


def main() -> int:
    result = run_check()
    if result["status"] != "ok":
        print(f"[ERROR] {result['checked_at']}: {result['error']}", file=sys.stderr)
        return 1
    print(
        f"[OK] {result['checked_at']}: events={result['events_count']}, "
        f"changes={result['changes_count']}, registrations_ok={result['registrations_ok']}, "
        f"registrations_failed={result['registrations_failed']}, "
        f"emails_sent={result['emails_sent']}, baseline={result['is_baseline']}"
    )
    if result.get("email_error"):
        print(f"[EMAIL ERROR] {result['email_error']}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
