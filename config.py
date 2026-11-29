import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent

TARGET_URL = os.environ.get(
    "TARGET_URL",
    "https://michalek-beach.rezervuju.cz/training?event_group_id=35",
)
TARGET_BASE_URL = os.environ.get(
    "TARGET_BASE_URL",
    "https://michalek-beach.rezervuju.cz",
)

DB_PATH = os.environ.get("DB_PATH", str(BASE_DIR / "monitor.db"))
LOCK_PATH = os.environ.get("LOCK_PATH", str(Path(DB_PATH).with_suffix(".lock")))

EMAIL_MATCH_PHRASE = os.environ.get("EMAIL_MATCH_PHRASE", "PÁTEČNÍ VOLNÁ HRA")
MAIL_TO = os.environ.get("MAIL_TO", "sporilov@volny.cz")
MAIL_FROM = os.environ.get("MAIL_FROM", "monitor@martinh.jmnet.cz")

SMTP_HOST = os.environ.get("SMTP_HOST", "127.0.0.1")
SMTP_PORT = int(os.environ.get("SMTP_PORT", "25"))
SMTP_USER = os.environ.get("SMTP_USER", "")
SMTP_PASS = os.environ.get("SMTP_PASS", "")
SMTP_USE_TLS = os.environ.get("SMTP_USE_TLS", "false").lower() in ("1", "true", "yes")
SMTP_USE_SSL = os.environ.get("SMTP_USE_SSL", "false").lower() in ("1", "true", "yes")
SMTP_TIMEOUT = int(os.environ.get("SMTP_TIMEOUT", "15"))

AUTO_REGISTER_ENABLED = os.environ.get("AUTO_REGISTER_ENABLED", "false").lower() in (
    "1",
    "true",
    "yes",
)
REZERVUJU_EMAIL = os.environ.get("REZERVUJU_EMAIL", "")
REZERVUJU_PASSWORD = os.environ.get("REZERVUJU_PASSWORD", "")

SECRET_KEY = os.environ.get("SECRET_KEY", "jmnet-beach-monitor-local-key")
TIMEZONE_NAME = os.environ.get("TIMEZONE_NAME", "Europe/Prague")
CHECK_INTERVAL_LABEL = os.environ.get("CHECK_INTERVAL_LABEL", "Každých 40 minut")
