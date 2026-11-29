from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from bs4 import BeautifulSoup

import checker
import db
import registrar
import scraper

SAMPLE_HTML = """
<div id="sf_admin_container">
  <div id="sf_admin_content">
    <table cellspacing="0" class="table table-admin">
      <tbody>
        <tr class="sf_admin_row odd">
          <td class="sf_admin_date sf_admin_list_td_date">30. listopadu 2026</td>
          <td class="sf_admin_text sf_admin_list_td_name">Po 13:00 - 14:30 STŘEŠOVICE Trénink</td>
          <td class="sf_admin_text sf_admin_list_td_capacity_with_participations_count">8/4</td>
          <td class="sf_admin_date sf_admin_list_td_register_till">28. listopadu 2026 20:00</td>
          <td class="list_object_actions"><a href="/event/7115/detail">Detail</a></td>
        </tr>
        <tr class="sf_admin_row even">
          <td class="sf_admin_date sf_admin_list_td_date">4. prosince 2026</td>
          <td class="sf_admin_text sf_admin_list_td_name">PÁTEČNÍ VOLNÁ HRA 18:30 - 22:00 STŘEŠOVICE</td>
          <td class="sf_admin_text sf_admin_list_td_capacity_with_participations_count">22/25</td>
          <td class="sf_admin_date sf_admin_list_td_register_till">2. prosince 2026 20:00</td>
          <td class="list_object_actions"><a href="/event/7120/detail">Detail</a></td>
        </tr>
      </tbody>
    </table>
  </div>
</div>
"""

DETAIL_OPEN_HTML = """
<div class="modal_content">
  <div class="modal-body">
    <table class="participation"><tr><td class="registred_user">Novák Jan</td><td class="event_unregister"></td></tr></table>
  </div>
  <div class="modal-footer">
    <form method="post" action="/event/7135/register" class="navbar-form form form-inline form-event-register form-modal">
      <input type="hidden" name="participation[id]" id="participation_id" />
      <button type="submit" class="btn btn-primary">Registrovat</button>
    </form>
  </div>
</div>
"""

DETAIL_REGISTERED_HTML = """
<div class="modal_content">
  <div class="modal-body">
    <table class="participation">
      <tr>
        <td class="registred_user">Hanuš Martin</td>
        <td class="event_unregister"><a href="/event/unregister/86810" class="btn btn-danger">Odhlásit</a></td>
      </tr>
    </table>
  </div>
  <div class="modal-footer"></div>
</div>
"""


class MonitorTests(unittest.TestCase):
    def test_parse_events(self):
        events = scraper.parse_events(SAMPLE_HTML)
        self.assertEqual(len(events), 2)
        self.assertEqual(events[0].event_id, "7115")
        self.assertEqual(events[0].capacity, "8/4")
        self.assertEqual(
            events[0].detail_url,
            "https://michalek-beach.rezervuju.cz/event/7115/detail",
        )
        self.assertEqual(events[1].event_id, "7120")
        self.assertIn("PÁTEČNÍ VOLNÁ HRA", events[1].name)

    def test_parse_invalid_page_raises(self):
        with self.assertRaises(ValueError):
            scraper.parse_events("<html><body>Error 503</body></html>")

    def test_alert_matching_case_and_diacritics(self):
        self.assertTrue(
            checker.matches_alert_rule("PÁTEČNÍ VOLNÁ HRA 18:30 - 22:00 STŘEŠOVICE")
        )
        self.assertTrue(checker.matches_alert_rule("patecni volna hra 19:00"))
        self.assertFalse(
            checker.matches_alert_rule("St 18:00 - 19:30 STŘEŠOVICE Trénink")
        )

    def test_registrar_html_helpers(self):
        open_soup = BeautifulSoup(DETAIL_OPEN_HTML, "html.parser")
        self.assertFalse(registrar._has_unregister_action(open_soup))
        form_info = registrar._extract_register_form(open_soup)
        self.assertIsNotNone(form_info)
        action, payload = form_info
        self.assertEqual(action, "/event/7135/register")
        self.assertEqual(payload, {"participation[id]": ""})

        reg_soup = BeautifulSoup(DETAIL_REGISTERED_HTML, "html.parser")
        self.assertTrue(registrar._has_unregister_action(reg_soup))
        self.assertIsNone(registrar._extract_register_form(reg_soup))

    def test_auto_register_only_once_never_after_unregister_or_reappear(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "test.db")
            lock_path = str(Path(tmp) / "test.lock")

            ev_existing_friday = scraper.TrainingEvent(
                "7120",
                "4. prosince 2026",
                "PÁTEČNÍ VOLNÁ HRA 18:30 - 22:00 STŘEŠOVICE",
                "22/25",
                "2. prosince 2026 20:00",
                "https://michalek-beach.rezervuju.cz/event/7120/detail",
            )
            ev_regular = scraper.TrainingEvent(
                "7115",
                "30. listopadu 2026",
                "Po 13:00 Trénink",
                "8/4",
                "28. listopadu 2026 20:00",
                "https://michalek-beach.rezervuju.cz/event/7115/detail",
            )

            with (
                patch("mailer.send_added_alert_email", return_value=(True, None)) as mock_mail,
                patch(
                    "registrar.register_for_event",
                    return_value=registrar.RegistrationResult("registered", "OK"),
                ) as mock_reg,
            ):
                # 1. Baseline includes existing Friday event -> must NOT register or email
                res1 = checker.run_check(
                    db_path=db_path,
                    lock_path=lock_path,
                    events_override=[ev_regular, ev_existing_friday],
                    auto_register=True,
                )
                self.assertTrue(res1["is_baseline"])
                mock_reg.assert_not_called()
                mock_mail.assert_not_called()

                # 2. Brand-new Friday event appears -> registers ONCE and sends email
                ev_new_friday = scraper.TrainingEvent(
                    "7135",
                    "11. prosince 2026",
                    "PÁTEČNÍ VOLNÁ HRA 18:30 - 22:00 STŘEŠOVICE",
                    "22/0",
                    "9. prosince 2026 20:00",
                    "https://michalek-beach.rezervuju.cz/event/7135/detail",
                )
                res2 = checker.run_check(
                    db_path=db_path,
                    lock_path=lock_path,
                    events_override=[ev_regular, ev_existing_friday, ev_new_friday],
                    auto_register=True,
                )
                self.assertEqual(res2["registrations_ok"], 1)
                self.assertEqual(res2["emails_sent"], 1)
                mock_reg.assert_called_once_with(detail_url=ev_new_friday.detail_url)
                mock_mail.assert_called_once()
                sent_events = mock_mail.call_args.kwargs["matched_events"]
                self.assertEqual(sent_events[0]["registration_status"], "registered")

                # 3. User manually unregisters -> capacity drops (22/1 -> 22/0) -> modified, NO re-register
                ev_new_friday_after_unreg = scraper.TrainingEvent(
                    "7135",
                    "11. prosince 2026",
                    "PÁTEČNÍ VOLNÁ HRA 18:30 - 22:00 STŘEŠOVICE",
                    "22/1",
                    "9. prosince 2026 20:00",
                    "https://michalek-beach.rezervuju.cz/event/7135/detail",
                )
                res3 = checker.run_check(
                    db_path=db_path,
                    lock_path=lock_path,
                    events_override=[
                        ev_regular,
                        ev_existing_friday,
                        ev_new_friday_after_unreg,
                    ],
                    auto_register=True,
                )
                self.assertEqual(res3["changes_count"], 1)
                self.assertEqual(res3["registrations_ok"], 0)
                self.assertEqual(mock_reg.call_count, 1)

                # 4. Event temporarily vanishes and reappears -> seen_events + registrations block re-register!
                checker.run_check(
                    db_path=db_path,
                    lock_path=lock_path,
                    events_override=[ev_regular, ev_existing_friday],
                    auto_register=True,
                )
                res5 = checker.run_check(
                    db_path=db_path,
                    lock_path=lock_path,
                    events_override=[
                        ev_regular,
                        ev_existing_friday,
                        ev_new_friday_after_unreg,
                    ],
                    auto_register=True,
                )
                self.assertEqual(res5["registrations_ok"], 0)
                self.assertEqual(mock_reg.call_count, 1)

                with db.get_connection(db_path) as conn:
                    last_change = conn.execute(
                        "SELECT registration_status FROM changes ORDER BY id DESC LIMIT 1"
                    ).fetchone()
                    self.assertEqual(last_change["registration_status"], "skipped_seen")

    def test_migration_backfills_seen_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = str(Path(tmp) / "legacy.db")
            conn = sqlite3.connect(db_path)
            conn.executescript(
                """
                CREATE TABLE events (
                    event_id TEXT PRIMARY KEY,
                    date TEXT NOT NULL,
                    name TEXT NOT NULL,
                    capacity TEXT NOT NULL,
                    register_till TEXT NOT NULL,
                    detail_url TEXT NOT NULL,
                    first_seen_at TEXT NOT NULL,
                    last_seen_at TEXT NOT NULL
                );
                CREATE TABLE checks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    checked_at TEXT NOT NULL,
                    status TEXT NOT NULL,
                    is_baseline INTEGER NOT NULL DEFAULT 0,
                    events_count INTEGER NOT NULL DEFAULT 0,
                    changes_count INTEGER NOT NULL DEFAULT 0,
                    emails_sent INTEGER NOT NULL DEFAULT 0,
                    error_message TEXT
                );
                CREATE TABLE changes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    check_id INTEGER,
                    detected_at TEXT NOT NULL,
                    change_type TEXT NOT NULL,
                    event_id TEXT NOT NULL,
                    event_date TEXT NOT NULL,
                    event_name TEXT NOT NULL,
                    details TEXT NOT NULL,
                    detail_url TEXT NOT NULL,
                    matched_alert INTEGER NOT NULL DEFAULT 0,
                    email_sent INTEGER NOT NULL DEFAULT 0,
                    email_error TEXT
                );
                INSERT INTO events VALUES (
                    '7120', '4. prosince 2026', 'PÁTEČNÍ VOLNÁ HRA', '22/25',
                    '2. prosince 2026 20:00', 'https://michalek-beach.rezervuju.cz/event/7120/detail',
                    '2026-11-29T19:46:08+01:00', '2026-11-29T19:46:08+01:00'
                );
                """
            )
            conn.close()

            db.init_db(db_path)
            with db.get_connection(db_path) as c:
                seen = c.execute(
                    "SELECT event_id FROM seen_events WHERE event_id = '7120'"
                ).fetchone()
                self.assertIsNotNone(seen)
                cols = {r["name"] for r in c.execute("PRAGMA table_info(changes)").fetchall()}
                self.assertIn("registration_status", cols)
                self.assertIn("registration_message", cols)


if __name__ == "__main__":
    unittest.main()
