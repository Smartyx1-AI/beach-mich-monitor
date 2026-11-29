from dataclasses import dataclass
import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup
import requests

import config
import scraper


@dataclass(frozen=True)
class RegistrationResult:
    status: str  # "registered", "already_registered", "unavailable", "failed"
    message: str


def _follow_meta_refresh(
    session: requests.Session,
    resp: requests.Response,
    timeout: int = 20,
) -> requests.Response:
    meta_match = re.search(
        r'<meta\s+http-equiv=["\']refresh["\']\s+content=["\']\d+;\s*url=([^"\']+)["\']',
        resp.text,
        flags=re.IGNORECASE,
    )
    if meta_match:
        next_url = urljoin(resp.url, meta_match.group(1).strip())
        resp = session.get(next_url, timeout=timeout)
        resp.raise_for_status()
    return resp


def _is_logged_in(soup: BeautifulSoup) -> bool:
    logout_link = soup.find("a", href=re.compile(r"/logout"))
    if logout_link is not None:
        return True
    navbar = soup.find("div", class_="navbar")
    if navbar and "odhlásit" in navbar.get_text(" ", strip=True).lower():
        return True
    return False


def _extract_logged_user_name(soup: BeautifulSoup) -> str | None:
    navbar = soup.find("div", class_="navbar")
    if not navbar:
        return None
    texts = [t.strip() for t in navbar.get_text("\n").splitlines() if t.strip()]
    for idx, text in enumerate(texts):
        if text.lower() in ("účet", "ucet") and idx > 0:
            return texts[idx - 1]
    return None


def _has_unregister_action(soup: BeautifulSoup) -> bool:
    return soup.find("a", href=re.compile(r"/event/unregister/")) is not None


def _extract_register_form(soup: BeautifulSoup) -> tuple[str, dict[str, str]] | None:
    form = soup.find("form", class_=re.compile(r"\bform-event-register\b"))
    if form is None:
        form = soup.find("form", action=re.compile(r"/event/\d+/register"))
    if form is None:
        return None

    action = (form.get("action") or "").strip()
    if not action:
        return None

    payload: dict[str, str] = {}
    for inp in form.find_all("input"):
        name = inp.get("name")
        if not name:
            continue
        inp_type = (inp.get("type") or "text").lower()
        if inp_type in ("checkbox", "radio") and not inp.has_attr("checked"):
            continue
        if inp_type in ("submit", "button", "image"):
            continue
        payload[name] = inp.get("value", "")

    for sel in form.find_all("select"):
        name = sel.get("name")
        if not name:
            continue
        selected = sel.find("option", selected=True) or sel.find("option")
        if selected is not None:
            payload[name] = selected.get("value", selected.get_text(strip=True))

    return action, payload


def login_session(
    email: str | None = None,
    password: str | None = None,
    timeout: int = 20,
) -> tuple[requests.Session, str | None]:
    user_email = email if email is not None else config.REZERVUJU_EMAIL
    user_password = password if password is not None else config.REZERVUJU_PASSWORD
    if not user_email or not user_password:
        raise ValueError("Chybí přihlašovací údaje (REZERVUJU_EMAIL / REZERVUJU_PASSWORD).")

    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": scraper.USER_AGENT,
            "Accept-Language": "cs,en;q=0.9",
        }
    )

    resp = session.get(config.TARGET_URL, timeout=timeout)
    resp.raise_for_status()
    resp = _follow_meta_refresh(session, resp, timeout=timeout)

    soup = BeautifulSoup(resp.text, "html.parser")
    login_form = soup.find("form", action=re.compile(r"/login"))
    login_url = urljoin(
        config.TARGET_BASE_URL,
        login_form["action"] if login_form and login_form.get("action") else "/login",
    )

    payload: dict[str, str] = {}
    if login_form:
        for inp in login_form.find_all("input"):
            name = inp.get("name")
            if name and (inp.get("type") or "").lower() != "submit":
                payload[name] = inp.get("value", "")
    payload["login[email]"] = user_email
    payload["login[password]"] = user_password

    r_login = session.post(login_url, data=payload, timeout=timeout, allow_redirects=True)
    r_login.raise_for_status()
    r_login = _follow_meta_refresh(session, r_login, timeout=timeout)

    soup_after = BeautifulSoup(r_login.text, "html.parser")
    if not _is_logged_in(soup_after):
        # Double-check on target page in case login redirected oddly
        r_check = session.get(config.TARGET_URL, timeout=timeout)
        r_check.raise_for_status()
        r_check = _follow_meta_refresh(session, r_check, timeout=timeout)
        soup_after = BeautifulSoup(r_check.text, "html.parser")
        if not _is_logged_in(soup_after):
            raise RuntimeError(
                f"Přihlášení na rezervuju.cz jako {user_email} selhalo (zkontroluj e-mail/heslo)."
            )

    return session, _extract_logged_user_name(soup_after)


def test_login(
    email: str | None = None,
    password: str | None = None,
) -> tuple[bool, str]:
    try:
        _, display_name = login_session(email=email, password=password)
        account = email or config.REZERVUJU_EMAIL
        if display_name:
            return True, f"Přihlášení jako {account} ({display_name}) proběhlo úspěšně."
        return True, f"Přihlášení jako {account} proběhlo úspěšně."
    except Exception as exc:
        return False, str(exc)


def register_for_event(
    detail_url: str,
    email: str | None = None,
    password: str | None = None,
    timeout: int = 20,
    session: requests.Session | None = None,
) -> RegistrationResult:
    try:
        if session is None:
            session, _ = login_session(email=email, password=password, timeout=timeout)

        r_detail = session.get(detail_url, timeout=timeout)
        r_detail.raise_for_status()
        soup_detail = BeautifulSoup(r_detail.text, "html.parser")

        if _has_unregister_action(soup_detail):
            return RegistrationResult(
                status="already_registered",
                message="Uživatel už byl na tento trénink přihlášen.",
            )

        form_info = _extract_register_form(soup_detail)
        if form_info is None:
            return RegistrationResult(
                status="unavailable",
                message="Formulář pro registraci není v detailu tréninku dostupný (pravděpodobně po deadlinu nebo uzavřeno).",
            )

        action_path, payload = form_info
        register_url = urljoin(config.TARGET_BASE_URL, action_path)

        r_post = session.post(
            register_url,
            data=payload,
            headers={
                "X-Requested-With": "XMLHttpRequest",
                "Referer": config.TARGET_URL,
            },
            timeout=timeout,
            allow_redirects=True,
        )
        if r_post.status_code not in (200, 204, 205, 302):
            r_post.raise_for_status()

        # Verify registration directly by reloading the detail modal
        r_verify = session.get(detail_url, timeout=timeout)
        r_verify.raise_for_status()
        soup_verify = BeautifulSoup(r_verify.text, "html.parser")

        if _has_unregister_action(soup_verify):
            return RegistrationResult(
                status="registered",
                message="Úspěšně zaregistrováno na trénink (ověřeno v seznamu účastníků).",
            )

        # Fallback: extract any error alert from response
        err_soup = BeautifulSoup(r_post.text, "html.parser")
        alert = err_soup.find(class_=re.compile(r"alert|error"))
        extra = alert.get_text(" ", strip=True) if alert else f"HTTP {r_post.status_code}"
        return RegistrationResult(
            status="failed",
            message=f"Registrace nebyla potvrzena v seznamu účastníků ({extra}).",
        )
    except Exception as exc:
        return RegistrationResult(
            status="failed",
            message=f"Chyba při registraci: {exc}",
        )
