from dataclasses import dataclass
import hashlib
import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup
import requests

import config

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)


@dataclass(frozen=True)
class TrainingEvent:
    event_id: str
    date: str
    name: str
    capacity: str
    register_till: str
    detail_url: str


def _clean_text(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def fetch_html(url: str | None = None, timeout: int = 20) -> str:
    target = url or config.TARGET_URL
    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": USER_AGENT,
            "Accept-Language": "cs,en;q=0.9",
        }
    )

    resp = session.get(target, timeout=timeout)
    resp.raise_for_status()
    html = resp.text

    # Rezervuju.cz sets a Symfony session cookie on the first request and returns
    # a meta-refresh back to the same URL. Follow it once with the session cookie.
    meta_match = re.search(
        r'<meta\s+http-equiv=["\']refresh["\']\s+content=["\']\d+;\s*url=([^"\']+)["\']',
        html,
        flags=re.IGNORECASE,
    )
    if meta_match:
        next_url = urljoin(target, meta_match.group(1).strip())
        resp = session.get(next_url, timeout=timeout)
        resp.raise_for_status()
        html = resp.text

    return html


def parse_events(html: str, base_url: str | None = None) -> list[TrainingEvent]:
    root_url = base_url or config.TARGET_BASE_URL
    soup = BeautifulSoup(html, "html.parser")

    container = soup.find(id="sf_admin_container")
    if container is None:
        raise ValueError(
            "Načtená stránka neobsahuje očekávaný blok #sf_admin_container."
        )

    table = container.find("table", class_="table-admin")
    if table is None:
        # The page may temporarily display an empty state message instead of a table.
        if "žádné" in container.get_text(" ", strip=True).lower():
            return []
        raise ValueError(
            "Načtená stránka neobsahuje očekávanou tabulku tréninků (table.table-admin)."
        )

    tbody = table.find("tbody")
    if tbody is None:
        return []

    events: list[TrainingEvent] = []
    seen_ids: set[str] = set()

    for row in tbody.find_all("tr", class_="sf_admin_row"):
        date_td = row.find("td", class_="sf_admin_list_td_date")
        name_td = row.find("td", class_="sf_admin_list_td_name")
        cap_td = row.find(
            "td", class_="sf_admin_list_td_capacity_with_participations_count"
        )
        reg_td = row.find("td", class_="sf_admin_list_td_register_till")
        detail_link = row.find("a", href=True)

        date_text = _clean_text(date_td.get_text(" ")) if date_td else ""
        name_text = _clean_text(name_td.get_text(" ")) if name_td else ""
        cap_text = _clean_text(cap_td.get_text(" ")) if cap_td else ""
        reg_text = _clean_text(reg_td.get_text(" ")) if reg_td else ""

        href = detail_link["href"].strip() if detail_link else ""
        detail_url = urljoin(root_url, href) if href else config.TARGET_URL

        id_match = re.search(r"/event/(\d+)", href)
        if id_match:
            event_id = id_match.group(1)
        else:
            fallback_key = f"{date_text}|{name_text}|{reg_text}"
            event_id = "hash-" + hashlib.sha256(fallback_key.encode("utf-8")).hexdigest()[:12]

        if event_id in seen_ids:
            continue
        seen_ids.add(event_id)

        events.append(
            TrainingEvent(
                event_id=event_id,
                date=date_text,
                name=name_text,
                capacity=cap_text,
                register_till=reg_text,
                detail_url=detail_url,
            )
        )

    return events


def fetch_events(url: str | None = None) -> list[TrainingEvent]:
    html = fetch_html(url=url)
    return parse_events(html)
