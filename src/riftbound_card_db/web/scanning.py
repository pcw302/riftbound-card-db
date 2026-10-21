"""Scanning in the web app: the recognition models, and scans waiting for review.

A web scan takes two requests: the upload (find and identify the cards) and the review
(the user confirms each card). In between, the scan is kept in its own folder,
data/pending_scans/<token>/, holding scan.json, the photo and one crop per card:
  - not in memory, so restarting the app doesn't lose a half-reviewed scan;
  - not in collection.db, because it is temporary: only the confirmed scan is
    recorded there, by db.save_scan, exactly like the command line's `scan`.
The token is random and the folder records whose scan it is, so nobody else can open it.
"""

import json
import secrets
import shutil
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Protocol

from PIL import Image

from riftbound_card_db.catalog.images import image_file_name
from riftbound_card_db.catalog.lookup import CardInfo, card_details
from riftbound_card_db.catalog.prices import CardPrice, default_finish
from riftbound_card_db.collection.scan import ScannedCard, scan_photo
from riftbound_card_db.errors import PipelineError
from riftbound_card_db.files import read_json_object

PENDING_DAYS = 1  # unfinished reviews older than this are deleted
CROP_QUALITY = 85


class Scanner(Protocol):
    """Finds and identifies the cards in a photo. Tests swap in a fake without AI models."""

    def scan(self, photo: Image.Image) -> list[ScannedCard]: ...


class ModelScanner:
    """The real models: AI detector, CLIP index and text reader, loaded once (about 4 s)
    when the web app starts rather than on every scan."""

    def __init__(self, data_dir: Path) -> None:
        # Slow imports (PyTorch, Ultralytics), only made when the web app really scans.
        from riftbound_card_db.vision.ai_detect import AIDetector
        from riftbound_card_db.vision.embed import Embedder
        from riftbound_card_db.vision.index import load_index
        from riftbound_card_db.vision.read_text import CardTextReader

        self.catalog_db = data_dir / "catalog.db"
        self.index = load_index(self.catalog_db, data_dir / "index")
        self.embedder = Embedder()
        self.detector = AIDetector()
        self.reader = CardTextReader(self.catalog_db)
        # FastAPI runs each scan on a worker thread. One scan at a time: the models
        # already use every CPU core, and they aren't written to be shared between threads.
        self.lock = threading.Lock()

    def scan(self, photo: Image.Image) -> list[ScannedCard]:
        with self.lock:
            return scan_photo(photo, self.index, self.embedder, self.catalog_db, self.detector, self.reader)


@dataclass
class PendingCard:
    corners: list[list[float]]  # where the card is in the photo, for the scan record
    predicted_id: str  # the app's best guess ("" if none of its matches is in the catalog)
    predicted_score: float
    options: list[str]  # card ids to choose from: the app's candidates, then search results
    scores: dict[str, float]  # picture similarity of the app's candidates
    confident: bool
    several_printings: bool
    show_scores: bool
    how: str
    choice: str | None  # the card id to add; None = skip this card
    search: str = ""  # the last name searched for this card
    finish: str = "normal"  # 'normal' or 'foil'; the camera can't tell, so the user can change it


@dataclass
class PendingScan:
    token: str
    user_id: int  # who scanned
    owner_id: int  # whose collection the cards go to
    photo_suffix: str  # e.g. ".jpg", kept so the stored photo keeps its type
    created_at: float
    cards: list[PendingCard] = field(default_factory=list)


def pending_card(card: ScannedCard, prices: dict[str, CardPrice]) -> PendingCard:
    options = [candidate.card.id for candidate in card.candidates]
    return PendingCard(
        corners=card.detection.corners.round(1).tolist(),
        predicted_id=options[0] if options else "",
        predicted_score=card.identification.best.score,
        options=options,
        scores={candidate.card.id: round(candidate.score, 3) for candidate in card.candidates},
        confident=card.confident,
        several_printings=card.several_printings,
        show_scores=card.show_scores,
        how=card.how,
        choice=options[0] if options else None,  # the best guess is ticked, as Enter does in the CLI
        finish=default_finish(prices, options[0]) if options else "normal",  # foil for foil-only cards
    )


def start_review(
    pending_dir: Path, user_id: int, owner_id: int, photo_bytes: bytes, photo_suffix: str, cards: list[ScannedCard],
    prices: dict[str, CardPrice],
) -> PendingScan:
    """Save a scanned photo for review and return it (its token is the review page's address).
    prices: for the candidates, to preset each card's finish."""
    remove_old(pending_dir)
    scan = PendingScan(secrets.token_urlsafe(16), user_id, owner_id, photo_suffix, time.time(),
                       [pending_card(card, prices) for card in cards])
    folder = pending_dir / scan.token
    folder.mkdir(parents=True)
    (folder / "photo").write_bytes(photo_bytes)
    for number, card in enumerate(cards, start=1):
        card.detection.crop.save(folder / f"card-{number}.jpg", quality=CROP_QUALITY)
    save_review(pending_dir, scan)
    return scan


def save_review(pending_dir: Path, scan: PendingScan) -> None:
    path = pending_dir / scan.token / "scan.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(asdict(scan)), encoding="utf-8")
    tmp.replace(path)  # never leaves a half-written scan.json


def load_review(pending_dir: Path, token: str, user_id: int) -> PendingScan:
    """The scan waiting for review, if it belongs to user_id. Raises NotFound otherwise:
    someone else's scan gets the same answer as a missing one, so tokens can't be probed."""
    # The token comes from the address bar: allow only the characters token_urlsafe makes,
    # so ".." or "/" can't reach another folder.
    if not token or not all(c.isalnum() or c in "-_" for c in token):
        raise NotFound
    path = pending_dir / token / "scan.json"
    if not path.is_file():
        raise NotFound
    data = read_json_object(path, ("token", "user_id", "owner_id", "photo_suffix", "created_at", "cards"),
                            "Scan the photo again.")
    scan = PendingScan(**{**data, "cards": [PendingCard(**card) for card in data["cards"]]})
    if scan.user_id != user_id:
        raise NotFound
    return scan


def photo_bytes(pending_dir: Path, scan: PendingScan) -> bytes:
    return (pending_dir / scan.token / "photo").read_bytes()


def crop_path(pending_dir: Path, scan: PendingScan, number: int) -> Path:
    if not 1 <= number <= len(scan.cards):
        raise NotFound
    return pending_dir / scan.token / f"card-{number}.jpg"


def saved_finish(card: PendingCard, prices: dict[str, CardPrice]) -> str:
    """The finish to save for the chosen card: what the user picked, unless the card is only
    sold in one finish (the toggle was preset for the best guess, and the user may have
    chosen another card since)."""
    price = prices.get(card.choice or "")
    if price is not None and len(price.finishes) == 1:
        return next(iter(price.finishes))
    return card.finish


def finish_review(pending_dir: Path, scan: PendingScan) -> None:
    shutil.rmtree(pending_dir / scan.token, ignore_errors=True)


def remove_old(pending_dir: Path, now: float | None = None) -> None:
    """Delete reviews nobody finished, so abandoned photos don't pile up."""
    if not pending_dir.is_dir():
        return
    cutoff = (now if now is not None else time.time()) - PENDING_DAYS * 24 * 60 * 60
    for folder in pending_dir.iterdir():
        if folder.is_dir() and folder.stat().st_mtime < cutoff:
            shutil.rmtree(folder, ignore_errors=True)


@dataclass(frozen=True)
class Option:
    card: CardInfo
    note: str  # e.g. "same picture": the photo can't tell these printings apart


@dataclass(frozen=True)
class ReviewCard:
    number: int  # 1 = first card found in the photo
    pending: PendingCard
    options: list[Option]
    best_image: str | None  # the best guess's picture in data/images/, if downloaded


def review_cards(scan: PendingScan, catalog_db: Path, images_dir: Path) -> list[ReviewCard]:
    """What the review page shows for each card: the choices with their catalog details."""
    details = card_details(catalog_db, [card_id for card in scan.cards for card_id in card.options])
    shown = []
    for number, card in enumerate(scan.cards, start=1):
        best = details.get(card.predicted_id)
        options = []
        for card_id in card.options:
            info = details.get(card_id)
            if info is None:
                continue  # removed from the catalog since the scan
            same_picture = best is not None and card_id != best.id and info.image_url == best.image_url
            note = "same picture" if same_picture else ""
            if card.show_scores and card_id in card.scores:
                note = ", ".join(filter(None, [note, f"score {card.scores[card_id]:.2f}"]))
            options.append(Option(info, note))
        image = image_file_name(best.image_url) if best else None
        best_image = image if image and (images_dir / image).is_file() else None
        shown.append(ReviewCard(number, card, options, best_image))
    return shown


class NotFound(Exception):
    """Shown as a 404 page with a suggested fix, like PipelineError. The default is for
    a review that doesn't exist (or isn't this user's)."""

    def __init__(
        self,
        message: str = "There is no scan to review at this address.",
        fix: str = "It was already added, or it is more than a day old. Scan the photo again.",
    ) -> None:
        super().__init__(message)
        self.message = message
        self.fix = fix


def no_scanner() -> PipelineError:
    return PipelineError(
        "Scanning isn't available: the recognition models weren't loaded.",
        "Start the app with `uv run riftbound-card-db web`, which loads them.",
    )
