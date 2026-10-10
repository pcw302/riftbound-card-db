"""Validate one raw download folder and turn it into a clean list of cards and sets.

All problems are collected before anything stops, so one run shows the user
everything that is wrong. Errors block the build; warnings are printed but the
build continues.
"""

import json
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import BaseModel, ValidationError

from riftbound_card_db.catalog.models import Card, Set
from riftbound_card_db.errors import PipelineError
from riftbound_card_db.files import JsonObject, read_json_object, sha256_of

REFETCH_FIX = "Run `uv run riftbound-card-db update` to download fresh data."


@dataclass
class Problem:
    severity: str  # "error" or "warning"
    where: str  # e.g. "cards.json item 12 (ogn-001-298)"
    message: str
    fix: str

    def __str__(self) -> str:
        return f"[{self.severity.upper()}] {self.where}: {self.message}\n    fix: {self.fix}"


@dataclass
class Catalog:
    cards: list[Card]
    sets: list[Set]
    raw_dir: Path
    raw_sha256: str  # combined hash of the raw files, recorded in the database
    problems: list[Problem] = field(default_factory=list)

    @property
    def warnings(self) -> list[Problem]:
        return [p for p in self.problems if p.severity == "warning"]


class ValidationFailed(PipelineError):
    def __init__(self, problems: list[Problem]) -> None:
        self.problems = problems
        errors = [p for p in problems if p.severity == "error"]
        report = "\n".join(str(p) for p in problems)
        super().__init__(
            f"Catalog validation failed with {len(errors)} error(s):\n{report}",
            "Fix the issues listed above. Nothing was written to the database.",
        )


def load_raw(raw_dir: Path) -> tuple[JsonObject, JsonObject, str]:
    """Read the manifest and check every file's sha256 before trusting its contents."""
    if not (raw_dir / "manifest.json").is_file():
        raise PipelineError(f"No manifest.json in {raw_dir}.", REFETCH_FIX)
    manifest = read_json_object(raw_dir / "manifest.json", ("files",), REFETCH_FIX)

    data: dict[str, JsonObject] = {}
    for name in ("cards.json", "sets.json"):
        path = raw_dir / name
        if not path.is_file():
            raise PipelineError(f"Missing {name} in {raw_dir}.", REFETCH_FIX)
        if sha256_of(path) != manifest["files"].get(name):
            raise PipelineError(
                f"{path} doesn't match the checksum in manifest.json; it was edited or corrupted.",
                f"Raw files must not be edited by hand. Delete {raw_dir} and run `update` again.",
            )
        data[name] = read_json_object(path, ("total", "items"), REFETCH_FIX)
        if not isinstance(data[name]["items"], list):
            raise PipelineError(f"{path}: 'items' should be a list.", REFETCH_FIX)
    combined = "".join(manifest["files"][n] for n in sorted(manifest["files"]))
    return data["cards.json"], data["sets.json"], combined


def parse_records[M: BaseModel](raw: JsonObject, model: type[M], file_name: str, problems: list[Problem]) -> list[M]:
    """Validate each item with the pydantic model; record a problem for each bad one.

    M is a type parameter: called with model=Card it returns list[Card], with
    model=Set it returns list[Set].
    """
    good: list[M] = []
    for i, item in enumerate(raw["items"]):
        try:
            good.append(model.model_validate(item))
        except ValidationError as e:
            label = (item.get("riftbound_id") or item.get("set_id") or item.get("id", "?")) if isinstance(item, dict) else "?"
            for err in e.errors():
                field_path = ".".join(str(p) for p in err["loc"])
                problems.append(
                    Problem(
                        "error",
                        f"{file_name} item {i} ({label}) field '{field_path}'",
                        err["msg"],
                        "If the API changed this field, update catalog/models.py; otherwise re-fetch.",
                    )
                )
    return good


def check_totals(raw: JsonObject, file_name: str, problems: list[Problem]) -> None:
    if len(raw["items"]) != raw["total"]:
        problems.append(
            Problem(
                "error",
                file_name,
                f"got {len(raw['items'])} items but the API reported a total of {raw['total']} "
                "(a page was missing or the data changed during the download)",
                REFETCH_FIX,
            )
        )


def drop_stale_duplicates(cards: list[Card], problems: list[Problem]) -> list[Card]:
    """Remove stale copies of a card that the API lists twice.

    Rule: if several records share a riftbound_id and some have a tcgplayer_id,
    the ones without a tcgplayer_id are stale copies and are dropped. (In the
    2026-10 data, every duplicated Vendetta card has one such stale copy.)
    Records that all have a tcgplayer_id are real separate products, e.g. a
    normal and a "(Metal)" printing, and are kept.
    """
    groups: defaultdict[str, list[Card]] = defaultdict(list)
    for card in cards:
        groups[card.riftbound_id].append(card)
    drop = {
        c.id
        for group in groups.values()
        if len(group) > 1 and any(c.tcgplayer_id for c in group)
        for c in group
        if c.tcgplayer_id is None
    }
    if drop:
        problems.append(
            Problem(
                "warning",
                "cards.json",
                f"dropped {len(drop)} stale duplicate record(s) (same riftbound_id, no tcgplayer_id)",
                "None needed; this is the documented de-duplication rule in catalog/checks.py.",
            )
        )
    return [c for c in cards if c.id not in drop]


def validate_raw(raw_dir: Path) -> Catalog:
    """Run every check on a raw folder. Raises ValidationFailed if any error is found."""
    raw_cards, raw_sets, raw_hash = load_raw(raw_dir)
    problems: list[Problem] = []

    check_totals(raw_cards, "cards.json", problems)
    check_totals(raw_sets, "sets.json", problems)
    cards = parse_records(raw_cards, Card, "cards.json", problems)
    sets = parse_records(raw_sets, Set, "sets.json", problems)

    for name, ids in (("cards.json", [c.id for c in cards]), ("sets.json", [s.set_id for s in sets])):
        for dup, n in Counter(ids).items():
            if n > 1:
                problems.append(Problem("error", name, f"id {dup!r} appears {n} times", REFETCH_FIX))

    known_sets = {s.set_id for s in sets}
    for set_id, n in Counter(c.set.set_id for c in cards).items():
        if set_id not in known_sets:
            problems.append(
                Problem("error", "cards.json", f"{n} card(s) belong to set {set_id!r}, which is not in sets.json", REFETCH_FIX)
            )

    # The set's card_count is "if known" per the API docs, so a mismatch is a warning.
    counts = Counter(c.set.set_id for c in cards)
    for s in sets:
        if counts[s.set_id] != s.card_count:
            problems.append(
                Problem(
                    "warning",
                    f"sets.json ({s.set_id})",
                    f"set lists {s.card_count} cards but {counts[s.set_id]} were downloaded",
                    "Usually the API is mid-update for a new set; re-run `update` later.",
                )
            )

    cards = drop_stale_duplicates(cards, problems)

    if any(p.severity == "error" for p in problems):
        raise ValidationFailed(problems)
    return Catalog(cards=cards, sets=sets, raw_dir=raw_dir, raw_sha256=raw_hash, problems=problems)
