"""Validate one raw download folder and turn it into a clean list of cards and sets.

All problems are collected before anything stops, so one run shows the user
everything that is wrong. Errors block the build; warnings are printed but the
build continues.
"""

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import BaseModel, ValidationError

from riftbound_card_db.catalog.models import Card, Set
from riftbound_card_db.catalog.supplement import SUPPLEMENT_FILE, extra_records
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
    raw_sha256: str  # the raw files' checksums joined together, recorded in the database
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
    # Checked separately for a clearer message than read_json_object's "does not exist".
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
    # The RiftHunt supplement (catalog/supplement.py), when the folder has one, is checked
    # the same way; validate_raw reads it.
    if SUPPLEMENT_FILE in manifest["files"] and sha256_of(raw_dir / SUPPLEMENT_FILE) != manifest["files"][SUPPLEMENT_FILE]:
        raise PipelineError(
            f"{raw_dir / SUPPLEMENT_FILE} doesn't match the checksum in manifest.json; it was edited or corrupted.",
            f"Raw files must not be edited by hand. Delete {raw_dir} and run `update` again.",
        )
    # One string that identifies this exact download: the per-file checksums
    # joined in file-name order. (It is a concatenation, not a new hash.)
    combined = ""
    for file_name in sorted(manifest["files"]):
        combined += manifest["files"][file_name]
    return data["cards.json"], data["sets.json"], combined


def add_supplement(raw_dir: Path, raw_cards: JsonObject, raw_sets: JsonObject, problems: list[Problem]) -> None:
    """Add the supplement's records for sets Riftcodex lacks (after the totals check, which
    is about Riftcodex's paging). They then get every check Riftcodex's records get."""
    path = raw_dir / SUPPLEMENT_FILE
    if not path.is_file():
        return
    body = read_json_object(path, ("cards", "sets"), REFETCH_FIX)
    known = {str(s.get("set_id")) for s in raw_sets["items"] if isinstance(s, dict)}
    cards, sets = extra_records(body, known)
    if not cards:
        return
    raw_cards["items"] = raw_cards["items"] + cards
    raw_sets["items"] = raw_sets["items"] + sets
    names = ", ".join(sorted(str(s["set_id"]) for s in sets))
    problems.append(Problem(
        "warning", SUPPLEMENT_FILE,
        f"{len(cards)} cards for {names} come from RiftHunt, because Riftcodex doesn't list "
        "that set yet; their ids are their printed codes",
        "Nothing to do now. When Riftcodex lists the set, see docs/radiance-plan.md.",
    ))


def item_label(item: object) -> str:
    """A short name for an item in error messages: its printed code, set id, or id."""
    if not isinstance(item, dict):
        return "?"
    label = str(item.get("riftbound_id") or item.get("set_id") or item.get("id", "?"))
    # A record added from supplement.json sits in the same list; say where it really came from.
    return label + (", from RiftHunt's supplement.json" if item.get("source") == "rifthunt" else "")


def parse_records[M: BaseModel](raw: JsonObject, model: type[M], file_name: str, problems: list[Problem]) -> list[M]:
    """Validate each item with the pydantic model; record a problem for each bad one.

    M is a type parameter: called with model=Card it returns list[Card], with
    model=Set it returns list[Set].
    """
    good: list[M] = []
    for item_number, item in enumerate(raw["items"]):
        try:
            good.append(model.model_validate(item))
        except ValidationError as e:
            label = item_label(item)
            # One item can break several rules; report each one.
            for error_detail in e.errors():
                # "loc" is the path to the bad field, e.g. ("classification", "rarity").
                field_path = ".".join(str(part) for part in error_detail["loc"])
                problems.append(
                    Problem(
                        "error",
                        f"{file_name} item {item_number} ({label}) field '{field_path}'",
                        error_detail["msg"],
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


def check_not_empty(raw: JsonObject, file_name: str, problems: list[Problem]) -> None:
    """An empty list is never a real catalog: the API was probably down or under maintenance."""
    if len(raw["items"]) == 0:
        problems.append(
            Problem(
                "error",
                file_name,
                "contains no items (the API may be down or under maintenance)",
                "Try `uv run riftbound-card-db update` again later, or use `--source snapshot`.",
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
    drop: set[str] = set()  # ids of the stale copies
    for group in groups.values():
        if len(group) < 2:
            continue  # not duplicated
        if not any(card.tcgplayer_id for card in group):
            continue  # none has a tcgplayer_id: can't tell which is stale, so keep them all
        for card in group:
            if card.tcgplayer_id is None:
                drop.add(card.id)
    if drop:
        problems.append(
            Problem(
                "warning",
                "cards.json",
                f"dropped {len(drop)} stale duplicate record(s) (same riftbound_id, no tcgplayer_id)",
                "None needed; this is the documented de-duplication rule in catalog/checks.py.",
            )
        )
    return [card for card in cards if card.id not in drop]


def drop_tokens(cards: list[Card], problems: list[Problem]) -> list[Card]:
    """Leave out token cards (supertype Token: Recruit, Bird // Bomb, Gold …).

    Decided with the user 2026-11-28: tokens are game pieces, not cards anyone collects,
    so they stay out of the catalog, the scanning index and the Cards page. (Runs after
    check_sets, whose card counts include them.)"""
    kept = [card for card in cards if card.classification.supertype != "Token"]
    if len(kept) < len(cards):
        problems.append(Problem(
            "warning", "cards.json", f"left out {len(cards) - len(kept)} token card(s)",
            "None needed; tokens aren't collected (catalog/checks.py::drop_tokens).",
        ))
    return kept


def check_unique_ids(file_name: str, ids: list[str], problems: list[Problem]) -> None:
    for duplicate_id, times in Counter(ids).items():
        if times > 1:
            problems.append(Problem("error", file_name, f"id {duplicate_id!r} appears {times} times", REFETCH_FIX))


def check_sets(cards: list[Card], sets: list[Set], problems: list[Problem]) -> None:
    """Every card's set must exist (error); each set's card_count should match (warning)."""
    cards_per_set = Counter(card.set.set_id for card in cards)
    known_sets = {card_set.set_id for card_set in sets}
    for set_id, card_count in cards_per_set.items():
        if set_id not in known_sets:
            problems.append(
                Problem(
                    "error",
                    "cards.json",
                    f"{card_count} card(s) belong to set {set_id!r}, which is not in sets.json",
                    REFETCH_FIX,
                )
            )

    # The set's card_count is "if known" per the API docs, so a mismatch is a warning.
    for card_set in sets:
        downloaded = cards_per_set[card_set.set_id]
        if downloaded != card_set.card_count:
            problems.append(
                Problem(
                    "warning",
                    f"sets.json ({card_set.set_id})",
                    f"set lists {card_set.card_count} cards but {downloaded} were downloaded",
                    "Usually the API is mid-update for a new set; re-run `update` later.",
                )
            )


def validate_raw(raw_dir: Path) -> Catalog:
    """Run every check on a raw folder. Raises ValidationFailed if any error is found."""
    raw_cards, raw_sets, raw_hash = load_raw(raw_dir)
    problems: list[Problem] = []

    check_not_empty(raw_cards, "cards.json", problems)
    check_not_empty(raw_sets, "sets.json", problems)
    check_totals(raw_cards, "cards.json", problems)
    check_totals(raw_sets, "sets.json", problems)
    add_supplement(raw_dir, raw_cards, raw_sets, problems)
    cards = parse_records(raw_cards, Card, "cards.json", problems)
    sets = parse_records(raw_sets, Set, "sets.json", problems)

    check_unique_ids("cards.json", [card.id for card in cards], problems)
    check_unique_ids("sets.json", [card_set.set_id for card_set in sets], problems)
    # check_sets runs BEFORE the stale duplicates are dropped, on purpose: the API's
    # set card_count includes those duplicates, so comparing after dropping them would
    # warn about every set that has some.
    check_sets(cards, sets, problems)
    cards = drop_stale_duplicates(cards, problems)
    cards = drop_tokens(cards, problems)

    if any(problem.severity == "error" for problem in problems):
        raise ValidationFailed(problems)
    return Catalog(cards=cards, sets=sets, raw_dir=raw_dir, raw_sha256=raw_hash, problems=problems)
