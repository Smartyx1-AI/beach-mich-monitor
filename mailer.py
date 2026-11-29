from email.message import EmailMessage
import smtplib

import config


REGISTRATION_LABELS = {
    "registered": "ÚSPĚŠNĚ ZAREGISTROVÁNO",
    "already_registered": "Už jsi byl přihlášen",
    "unavailable": "Registrace není dostupná",
    "skipped_seen": "Přeskočeno (trénink už byl dříve evidován)",
    "failed": "CHYBA REGISTRACE",
}


def send_email(subject: str, body: str, recipient: str | None = None) -> tuple[bool, str | None]:
    to_addr = recipient or config.MAIL_TO
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = config.MAIL_FROM
    msg["To"] = to_addr
    msg.set_content(body, charset="utf-8")

    try:
        if config.SMTP_USE_SSL:
            server = smtplib.SMTP_SSL(
                config.SMTP_HOST, config.SMTP_PORT, timeout=config.SMTP_TIMEOUT
            )
        else:
            server = smtplib.SMTP(
                config.SMTP_HOST, config.SMTP_PORT, timeout=config.SMTP_TIMEOUT
            )

        with server:
            if config.SMTP_USE_TLS and not config.SMTP_USE_SSL:
                server.starttls()
            if config.SMTP_USER:
                server.login(config.SMTP_USER, config.SMTP_PASS)
            server.send_message(msg)
        return True, None
    except Exception as exc:
        return False, str(exc)


def send_added_alert_email(
    matched_events: list[dict],
    detected_at_display: str,
) -> tuple[bool, str | None]:
    statuses = [ev.get("registration_status") for ev in matched_events]
    prefix = ""
    if any(s == "registered" for s in statuses):
        prefix = "[Zaregistrováno] "
    elif any(s == "failed" for s in statuses):
        prefix = "[Chyba registrace] "

    if len(matched_events) == 1:
        ev = matched_events[0]
        subject = f"{prefix}Nový trénink: {ev['name']} ({ev['date']})"
    else:
        subject = (
            f"{prefix}Přidány nové tréninky ({len(matched_events)}): "
            f"{config.EMAIL_MATCH_PHRASE}"
        )

    lines = [
        "Na sledovaném webu byl přidán nový trénink odpovídající hlídanému filtru.",
        "",
        f"Čas zjištění: {detected_at_display}",
        f"Sledovaná stránka: {config.TARGET_URL}",
        f"Hlídací filtr: {config.EMAIL_MATCH_PHRASE}",
        "",
        "Přidané tréninky:",
    ]
    for ev in matched_events:
        lines.extend(
            [
                f"- Název: {ev['name']}",
                f"  Datum: {ev['date']}",
                f"  Kapacita: {ev['capacity']}",
                f"  Registrovat do: {ev['register_till']}",
                f"  Detail: {ev['detail_url']}",
            ]
        )
        reg_status = ev.get("registration_status")
        reg_msg = ev.get("registration_message")
        if reg_status:
            label = REGISTRATION_LABELS.get(reg_status, reg_status)
            account = config.REZERVUJU_EMAIL or config.MAIL_TO
            lines.append(
                f"  Automatická registrace ({account}): {label} – {reg_msg or ''}"
            )
        lines.append("")

    return send_email(subject=subject, body="\n".join(lines))
