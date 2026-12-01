"""The ban list: card names that may not be in a constructed deck (Tournament Rules 601.2.d).

It lives in banned.json next to this file, committed, because bans change only a few times a
year and come from Riot's announcements, not from any API. Each entry is a name (bans cover
every printing) and the date the ban started, so the deck page can say since when.

The file is checked when read: a damaged file or a bad entry stops with a message instead of
quietly banning nothing. `check_names` checks the names against the catalog, because a
misspelt name would silently never match a card (`deck bans` runs it).
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from riftbound_card_db.catalog.match import normalise
from riftbound_card_db.errors import PipelineError
from riftbound_card_db.files import read_json_object

BANNED_FILE = Path(__file__).with_name("banned.json")
FIX = "Fix src/riftbound_card_db/decks/banned.json (see its \"note\"), or restore it with `git checkout`."
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


@dataclass(frozen=True)
class Ban:
    name: str  # as Riot writes it, e.g. "Draven, Vanquisher"
    since: str  # YYYY-MM-DD


@dataclass(frozen=True)
class BanList:
    format: str
    updated: str
    source: str
    bans: tuple[Ban, ...]

    @property
    def names(self) -> frozenset[str]:
        """The banned names, letters only, so "Draven, Vanquisher" matches "Draven - Vanquisher"."""
        return frozenset(normalise(ban.name) for ban in self.bans)

    def since(self, name: str) -> str | None:
        """When `name` was banned, or None if it isn't."""
        key = normalise(name)
        return next((ban.since for ban in self.bans if normalise(ban.name) == key), None)


def load_banned(path: Path = BANNED_FILE) -> BanList:
    data = read_json_object(path, ("format", "updated", "source", "banned"), FIX)
    if not isinstance(data["banned"], list):
        raise PipelineError(f"{path}: \"banned\" should be a list.", FIX)
    bans = []
    for number, entry in enumerate(data["banned"], start=1):
        name = entry.get("name") if isinstance(entry, dict) else None
        since = entry.get("since") if isinstance(entry, dict) else None
        if not isinstance(name, str) or not normalise(name):
            raise PipelineError(f"{path}: ban {number} has no card name.", FIX)
        if not isinstance(since, str) or not DATE.fullmatch(since):
            raise PipelineError(f"{path}: the ban on {name} needs a \"since\" date written YYYY-MM-DD.", FIX)
        bans.append(Ban(name, since))
    return BanList(str(data["format"]), str(data["updated"]), str(data["source"]), tuple(bans))


def unknown_names(ban_list: BanList, catalog_names: Iterable[str]) -> list[str]:
    """Banned names that match no card in the catalog (most likely a typo in banned.json)."""
    known = {normalise(name) for name in catalog_names}
    return [ban.name for ban in ban_list.bans if normalise(ban.name) not in known]


def check_names(ban_list: BanList, catalog_names: Iterable[str]) -> None:
    unknown = unknown_names(ban_list, catalog_names)
    if unknown:
        raise PipelineError(
            f"{len(unknown)} banned name(s) match no card in the catalog: {', '.join(unknown)}.",
            "Check their spelling in decks/banned.json against the Cards page; if the card's set is new, "
            "run `uv run riftbound-card-db update` first.",
        )
