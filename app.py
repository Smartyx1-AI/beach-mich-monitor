from flask import Flask, flash, jsonify, redirect, render_template, request, url_for

import checker
import config
import db
import mailer
import registrar

app = Flask(__name__)
app.secret_key = config.SECRET_KEY

db.init_db()


@app.template_filter("cz_dt")
def cz_dt_filter(iso_str: str | None) -> str:
    if not iso_str:
        return "–"
    try:
        return checker.format_czech_dt(iso_str)
    except Exception:
        return iso_str


@app.route("/", methods=["GET"])
def index():
    only_alert = request.args.get("only_alert") == "1"

    with db.get_connection() as conn:
        last_check = conn.execute(
            "SELECT * FROM checks ORDER BY id DESC LIMIT 1"
        ).fetchone()

        recent_checks = conn.execute(
            "SELECT * FROM checks ORDER BY id DESC LIMIT 15"
        ).fetchall()

        current_events_rows = conn.execute(
            "SELECT * FROM events ORDER BY rowid ASC"
        ).fetchall()

        registrations_rows = conn.execute(
            "SELECT * FROM registrations ORDER BY attempted_at DESC LIMIT 50"
        ).fetchall()

        if only_alert:
            changes_rows = conn.execute(
                """
                SELECT * FROM changes
                WHERE matched_alert = 1
                ORDER BY id DESC
                LIMIT 200
                """
            ).fetchall()
        else:
            changes_rows = conn.execute(
                "SELECT * FROM changes ORDER BY id DESC LIMIT 200"
            ).fetchall()

        totals = conn.execute(
            """
            SELECT
                COUNT(*) AS total_changes,
                COALESCE(SUM(CASE WHEN matched_alert = 1 THEN 1 ELSE 0 END), 0) AS alert_changes,
                COALESCE(SUM(CASE WHEN email_sent = 1 THEN 1 ELSE 0 END), 0) AS sent_emails
            FROM changes
            """
        ).fetchone()

        reg_totals = conn.execute(
            """
            SELECT
                COUNT(*) AS total_attempts,
                COALESCE(SUM(CASE WHEN status = 'registered' THEN 1 ELSE 0 END), 0) AS ok_count
            FROM registrations
            """
        ).fetchone()

    current_events = []
    matching_current_count = 0
    for row in current_events_rows:
        item = dict(row)
        item["is_watched"] = checker.matches_alert_rule(item["name"])
        if item["is_watched"]:
            matching_current_count += 1
        current_events.append(item)

    return render_template(
        "index.html",
        target_url=config.TARGET_URL,
        mail_to=config.MAIL_TO,
        match_phrase=config.EMAIL_MATCH_PHRASE,
        check_interval_label=config.CHECK_INTERVAL_LABEL,
        auto_register_enabled=config.AUTO_REGISTER_ENABLED,
        rezervuju_email=config.REZERVUJU_EMAIL,
        last_check=last_check,
        recent_checks=recent_checks,
        current_events=current_events,
        matching_current_count=matching_current_count,
        changes=changes_rows,
        registrations=registrations_rows,
        totals=totals,
        reg_totals=reg_totals,
        only_alert=only_alert,
    )


@app.route("/check", methods=["POST"])
def trigger_check():
    result = checker.run_check()
    if result["status"] != "ok":
        flash(f"Kontrola selhala: {result['error']}", "error")
    elif result["is_baseline"]:
        flash(
            f"Úvodní stav uložen: načteno {result['events_count']} tréninků. "
            "Od příští kontroly se budou zaznamenávat změny.",
            "info",
        )
    elif result["changes_count"] == 0:
        flash(
            f"Kontrola dokončena ({result['events_count']} tréninků): žádné změny.",
            "success",
        )
    else:
        msg = (
            f"Kontrola dokončena: zjištěno {result['changes_count']} změn "
            f"(celkem {result['events_count']} tréninků)."
        )
        if result.get("registrations_ok"):
            msg += f" Automaticky zaregistrováno: {result['registrations_ok']}×."
        if result.get("registrations_failed"):
            msg += f" Chyba registrace: {result['registrations_failed']}×."
        if result.get("emails_sent"):
            msg += f" Odesláno e-mailové upozornění na {config.MAIL_TO}."
        elif result.get("email_error"):
            msg += f" Odeslání e-mailu selhalo: {result['email_error']}"
        has_warn = bool(result.get("email_error") or result.get("registrations_failed"))
        flash(msg, "warning" if has_warn else "success")

    return redirect(url_for("index"))


@app.route("/test-email", methods=["POST"])
def trigger_test_email():
    now_display = checker.format_czech_dt(checker.now_prague().isoformat(timespec="seconds"))
    ok, err = mailer.send_email(
        subject="Test upozornění – sledování tréninků Michálek Beach",
        body=(
            "Toto je testovací e-mail z aplikace pro sledování změn na webu.\n\n"
            f"Čas odeslání: {now_display}\n"
            f"Sledovaná stránka: {config.TARGET_URL}\n"
            f"Hlídací filtr pro e-mail: přidaný trénink \"{config.EMAIL_MATCH_PHRASE}\"\n"
            f"Automatická registrace: {'ZAPNUTA (' + config.REZERVUJU_EMAIL + ')' if config.AUTO_REGISTER_ENABLED else 'VYPNUTA'}\n"
        ),
    )
    if ok:
        flash(f"Testovací e-mail byl předán k odeslání na {config.MAIL_TO}.", "success")
    else:
        flash(f"Odeslání testovacího e-mailu selhalo: {err}", "error")
    return redirect(url_for("index"))


@app.route("/test-login", methods=["POST"])
def trigger_test_login():
    ok, msg = registrar.test_login()
    flash(msg, "success" if ok else "error")
    return redirect(url_for("index"))


@app.route("/api/status", methods=["GET"])
def api_status():
    with db.get_connection() as conn:
        last_check = conn.execute(
            "SELECT * FROM checks ORDER BY id DESC LIMIT 1"
        ).fetchone()
        events = conn.execute("SELECT * FROM events ORDER BY rowid ASC").fetchall()
        changes = conn.execute(
            "SELECT * FROM changes ORDER BY id DESC LIMIT 50"
        ).fetchall()
        registrations = conn.execute(
            "SELECT * FROM registrations ORDER BY attempted_at DESC LIMIT 50"
        ).fetchall()

    return jsonify(
        {
            "target_url": config.TARGET_URL,
            "mail_to": config.MAIL_TO,
            "match_phrase": config.EMAIL_MATCH_PHRASE,
            "auto_register_enabled": config.AUTO_REGISTER_ENABLED,
            "rezervuju_email": config.REZERVUJU_EMAIL,
            "last_check": dict(last_check) if last_check else None,
            "events": [dict(r) for r in events],
            "changes": [dict(r) for r in changes],
            "registrations": [dict(r) for r in registrations],
        }
    )


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=8000, debug=True)
