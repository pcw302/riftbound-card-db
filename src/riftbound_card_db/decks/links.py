"""Deck links: turn a link to a deck on another site into its deck code.

Only Piltover Archive is read (docs/deck-import-plan.md):
  - `https://piltoverarchive.com/deckbuilder?code=CODE` holds the code itself: no download.
  - `https://piltoverarchive.com/decks/view/<id>` is a public deck page. We download that one
    page (its robots.txt allows /decks/view/) and take the code from its "Build" link
    (`/deckbuilder?code=...`), checked 2026-12-01.
Other sites draw their decks with JavaScript or ask robots not to read deck pages
(riftbound.gg), so for them the message says how to copy the deck code or list instead.

Safety: the server only ever downloads from `https://piltoverarchive.com`, a fixed address
built here from the deck id, never a link as typed, so a pasted link can't make the server
call anything else (no server-side request forgery). The page size and the wait are limited.
"""

import re
from collections.abc import Callable
from urllib.parse import parse_qs, urlsplit

import httpx

from riftbound_card_db.errors import PipelineError

PILTOVER = "piltoverarchive.com"
DECK_PAGE = "https://piltoverarchive.com/decks/view/{deck_id}"
DECK_ID = re.compile(r"^/decks/view/([0-9a-fA-F-]{36})/?$")  # a UUID
CODE_IN_PAGE = re.compile(r"/deckbuilder\?code=([A-Za-z2-7]+)")
MAX_PAGE_BYTES = 3_000_000  # a deck page is about 0.5 MB
TIMEOUT_SECONDS = 10
USER_AGENT = "riftbound-card-db (student project; reads one public deck page when a user pastes its link)"
# Sites people may paste links from, and what to do instead (the message names the site).
OTHER_SITES = {
    "riftbound.gg": "Riftbound.gg", "riftmana.com": "RiftMana", "riftdecks.com": "RiftDecks",
    "riftbound.zone": "Riftbound Zone", "mobalytics.gg": "Mobalytics", "riftbound.one": "riftbound.one",
    "riftwatch.gg": "Riftwatch",
}
COPY_INSTEAD = "On the deck's page there, copy its deck code (or export it as text) and paste that here."

Fetch = Callable[[str], str]  # url -> page text; tests pass a fake


def looks_like_link(text: str) -> bool:
    word = text.strip()
    return " " not in word and "\n" not in word and (word.lower().startswith(("http://", "https://"))
                                                     or PILTOVER in word.lower())


def download(url: str) -> str:
    """The page at a (fixed, Piltover Archive) address, or a PipelineError saying what failed."""
    try:
        with httpx.Client(timeout=TIMEOUT_SECONDS, headers={"User-Agent": USER_AGENT}, follow_redirects=False) as client:
            with client.stream("GET", url) as response:
                if response.status_code == 404:
                    raise PipelineError("Piltover Archive has no deck at that link (maybe it's private or was deleted).",
                                        "Check the link, or copy the deck code from the deck's page.")
                response.raise_for_status()
                data = bytearray()
                for chunk in response.iter_bytes():
                    data += chunk
                    if len(data) > MAX_PAGE_BYTES:
                        raise PipelineError("Piltover Archive's page was much bigger than a deck page.", COPY_INSTEAD)
                return data.decode("utf-8", errors="replace")
    except httpx.HTTPStatusError as e:
        raise PipelineError(f"Piltover Archive answered HTTP {e.response.status_code}.", COPY_INSTEAD) from e
    except httpx.HTTPError as e:
        raise PipelineError(f"Couldn't reach Piltover Archive ({type(e).__name__}).",
                            "Try again in a minute, or copy the deck code from the deck's page and paste that.") from e


def code_from_link(link: str, fetch: Fetch = download) -> str:
    """The deck code behind a deck link. Only Piltover Archive links are read."""
    text = link.strip()
    if "://" not in text:
        text = "https://" + text
    parts = urlsplit(text)
    host = (parts.hostname or "").lower().removeprefix("www.")
    if host != PILTOVER:
        site = OTHER_SITES.get(host, host or "that site")
        raise PipelineError(f"We can't read deck links from {site} (only Piltover Archive links).", COPY_INSTEAD)
    if parts.path.rstrip("/") == "/deckbuilder":
        codes = parse_qs(parts.query).get("code", [])
        if codes and codes[0].strip():
            return codes[0].strip()
    if match := DECK_ID.match(parts.path):
        page = fetch(DECK_PAGE.format(deck_id=match.group(1).lower()))  # our own address, from the id only
        found: set[str] = set(CODE_IN_PAGE.findall(page))
        if len(found) == 1:
            return found.pop()
        raise PipelineError("Couldn't find the deck code on that Piltover Archive page (the site may have changed).",
                            COPY_INSTEAD)
    raise PipelineError("That Piltover Archive link isn't a deck (it should look like piltoverarchive.com/decks/view/…).",
                        COPY_INSTEAD)
