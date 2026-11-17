"""Scanning in the web app: the recognition models, and scans waiting for review.

A web scan takes two requests: the upload (find and identify the cards) and the review
(the user confirms each card). In between, the scan is kept in its own folder,
data/pending_scans/<token>/, holding scan.json, the photo and one crop per card:
  - not in memory, so restarting the app doesn't lose a half-reviewed scan;
  - not in collection.db, because it is temporary: only the confirmed scan is
    recorded there, by db.save_scan, exactly like the command line's `scan`.
The token is random and the folder records whose scan it is, so nobody else can open it
(web/pending.py handles the tokens, that check, and deleting abandoned scans).
"""

import json
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Protocol

from PIL import Image

from riftbound_card_db.catalog.images import image_file_name
from riftbound_card_db.catalog.lookup import CardInfo, card_details
from riftbound_card_db.catalog.prices import CardPrice, finish_for
from riftbound_card_db.collection.scan import ScannedCard, scan_photo
from riftbound_card_db.errors import PipelineError
from riftbound_card_db.files import read_json_object
from riftbound_card_db.paths import DataPaths
from riftbound_card_db.web.pending import PendingFolders

CROP_QUALITY = 85


def pending_scans(pending_dir: Path) -> PendingFolders:
    """The folders of scans waiting for review (data/pending_scans/)."""
    return PendingFolders(pending_dir, "scan", "It was already added, or it is more than a day old. Scan the photo again.")


class Scanner(Protocol):
    """Finds and identifies the cards in a photo. Tests swap in a fake without AI models."""

    def scan(self, photo: Image.Image) -> list[ScannedCard]: ...

    def reload(self) -> None:
        """Load the models again after the admin page installed a new one."""


class ModelScanner:
    """The real models: AI detector, CLIP index and text reader, loaded once (about 4 s)
    when the web app starts rather than on every scan."""

    def __init__(self, paths: DataPaths) -> None:
        # Slow imports (PyTorch, Ultralytics), only made when the web app really scans.
        from riftbound_card_db.vision.ai_detect import AIDetector
        from riftbound_card_db.vision.embed import Embedder
        from riftbound_card_db.vision.index import load_index
        from riftbound_card_db.catalog.match import CardMatcher
        from riftbound_card_db.vision.read_text import CardTextReader

        self.catalog_db = paths.catalog_db
        self.index_dir = paths.index
        self.index = load_index(self.catalog_db, self.index_dir)
        self.embedder = Embedder()
        self.detector = AIDetector()
        self.reader = CardTextReader(CardMatcher(self.catalog_db))
        # FastAPI runs each scan on a worker thread. One scan at a time: the models
        # already use every CPU core, and they aren't written to be shared between threads.
        self.lock = threading.Lock()

    def scan(self, photo: Image.Image) -> list[ScannedCard]:
        with self.lock:
            return scan_photo(photo, self.index, self.embedder, self.catalog_db, self.detector, self.reader)

    def reload(self) -> None:
        """Re-read the identification layer (load_index applies it) and the detector weights,
        after the admin page installed new ones, so no restart is needed. Under the lock, so a
        scan never runs with half-replaced models; CLIP and the text reader don't change."""
        from riftbound_card_db.vision.ai_detect import AIDetector
        from riftbound_card_db.vision.index import load_index

        with self.lock:
            # Both are loaded before either is swapped in: if one fails, the old models stay.
            index, detector = load_index(self.catalog_db, self.index_dir), AIDetector()
            self.index, self.detector = index, detector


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
        finish=finish_for(prices, options[0] if options else None, "normal"),  # foil for foil-only cards
    )


def start_review(
    pending_dir: Path, user_id: int, owner_id: int, photo_bytes: bytes, photo_suffix: str, cards: list[ScannedCard],
    prices: dict[str, CardPrice],
) -> PendingScan:
    """Save a scanned photo for review and return it (its token is the review page's address).
    prices: for the candidates, to preset each card's finish."""
    token, folder = pending_scans(pending_dir).create()
    scan = PendingScan(token, user_id, owner_id, photo_suffix, time.time(), [pending_card(card, prices) for card in cards])
    (folder / "photo").write_bytes(photo_bytes)
    for number, card in enumerate(cards, start=1):
        card.detection.crop.save(folder / f"card-{number}.jpg", quality=CROP_QUALITY)
    save_review(pending_dir, scan)
    return scan


def save_review(pending_dir: Path, scan: PendingScan) -> None:
    path = pending_dir / scan.token / "scan.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(asdict(scan)), encoding="utf-8")
    tmp.replace(path)  # never leaves a half-written scan.json (and marks the folder as in use)


def load_review(pending_dir: Path, token: str, user_id: int) -> PendingScan:
    """The scan waiting for review, if it belongs to user_id. Raises NotFound otherwise:
    someone else's scan gets the same answer as a missing one, so tokens can't be probed."""
    pending = pending_scans(pending_dir)
    path = pending.folder(token) / "scan.json"
    if not path.is_file():
        raise pending.not_found()
    data = read_json_object(path, ("token", "user_id", "owner_id", "photo_suffix", "created_at", "cards"),
                            "Scan the photo again.")
    scan = PendingScan(**{**data, "cards": [PendingCard(**card) for card in data["cards"]]})
    pending.check_user(scan.user_id, user_id)
    return scan


def photo_bytes(pending_dir: Path, scan: PendingScan) -> bytes:
    return (pending_dir / scan.token / "photo").read_bytes()


def crop_path(pending_dir: Path, scan: PendingScan, number: int) -> Path:
    if not 1 <= number <= len(scan.cards):
        raise pending_scans(pending_dir).not_found()
    return pending_dir / scan.token / f"card-{number}.jpg"


def finish_review(pending_dir: Path, scan: PendingScan) -> None:
    pending_scans(pending_dir).remove(scan.token)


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


def no_scanner() -> PipelineError:
    return PipelineError(
        "Scanning isn't available: the recognition models weren't loaded.",
        "Start the app with `uv run riftbound-card-db web`, which loads them.",
    )
