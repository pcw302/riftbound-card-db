"""Scan a photo: find and identify every card, let the user confirm each one, save.

The steps are separate functions so the command line (now) and the web app
(step 6) can share them and only differ in how they ask the user:
  load_photo -> scan_photo -> review (interactive or automatic) -> save_reviewed_scan
"""

import hashlib
import io
import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageOps
from pillow_heif import register_heif_opener

from riftbound_card_db.catalog.lookup import CardInfo, card_details
from riftbound_card_db.collection.db import ScanCardRecord, can_edit, require, save_scan
from riftbound_card_db.errors import PipelineError
from riftbound_card_db.vision.detect import OUTPUT_SIZE, CardDetector, Detection, flatten
from riftbound_card_db.vision.embed import ImageEmbedder
from riftbound_card_db.vision.identify import Identification, identify
from riftbound_card_db.vision.index import Index
from riftbound_card_db.vision.read_text import CardReader, CardText

register_heif_opener()  # lets Pillow open iPhone HEIC photos

PHOTO_TIPS = (
    "Lay the cards flat on a plain table, not touching each other, with some table visible "
    "around them, and avoid strong glare. Then take the photo again."
)
# A card identified only by its picture with a best score under this is treated as no card
# (asked for by the user, 2026-11-30, at 0.40). Lowered to 0.25 on 2026-12-01 (the user's
# choice): 0.40 came from two well-lit phone photos (real cards >= 0.74), but foil and angled
# cards score lower. On every photo then available (labelled real photos, testers' uploads),
# false finds (a box, a playmat, a printed page) scored 0.23 or less and real cards 0.27 or
# more; 0.40 refused a tester's foil Riven (0.28) and 4 foil cards of the 18-card photo.
# The gap is small: check it again as more photos come in.
# A card whose printed code was read, or whose printed name was read with confidence, is
# always kept: reading beats the picture. An unsure name read is not enough (2026-12-01:
# OCR misread a printed page under a real card as 'willaw', loosely "Wild Claw", and the
# page was kept as a second card); every real card read by name scored 0.96 or more.
NO_CARD_BELOW = 0.25
NO_CARD = "No card was detected in the photo. Please try again."


def load_photo(path: Path) -> tuple[Image.Image, bytes]:
    """The photo, turned the right way up, plus its original bytes (kept as a record of the scan)."""
    if not path.is_file():
        raise PipelineError(f"{path} does not exist.", "Check the path. Windows files are under /mnt/c/Users/...")
    data = path.read_bytes()
    return decode_photo(data, str(path)), data


def decode_photo(data: bytes, name: str) -> Image.Image:
    """The photo in `data`, turned the right way up. `name` is only for the error message.
    Used directly by the web app, whose photos arrive as uploaded bytes, not files."""
    try:
        image = Image.open(io.BytesIO(data))
        image.load()
    except (OSError, ValueError) as e:  # Pillow raises these for files that aren't (complete) images
        raise PipelineError(f"Couldn't read {name} as an image ({e}).", "Use a JPG, PNG or HEIC photo.") from e
    # Phones often save a photo sideways plus a note saying "rotate me"; apply that note.
    return ImageOps.exif_transpose(image).convert("RGB")


@dataclass
class Candidate:
    card: CardInfo
    score: float


# How a card was identified, from most to least reliable (the order agreed with the user).
FROM_CODE = "code"  # its printed collector code was read, e.g. "UNL · 125/219"
FROM_NAME = "name"  # its printed name was read and matched to the catalog
FROM_IMAGE = "image"  # only the picture matched (CLIP)

# A printed name only counts as certain when OCR read it this well (1.0 = perfect).
CONFIDENT_NAME_SIMILARITY = 0.9
# The printed code is tiny: below this card height in the photo (pixels) it can't be read,
# so only the name is tried. (Phone photos of a few cards: ~1000 px. The 18-card image: ~190 px.)
MIN_CARD_HEIGHT_FOR_CODE = 500


@dataclass
class ScannedCard:
    detection: Detection
    identification: Identification  # the picture match, always made
    candidates: list[Candidate]  # the choices to offer, best first
    source: str = FROM_IMAGE  # FROM_CODE, FROM_NAME or FROM_IMAGE
    confident: bool = True
    several_printings: bool = False  # the best choice looks identical to another printing (e.g. Metal)
    text: CardText | None = None  # what was read from the card, if reading was used

    @property
    def needs_confirmation(self) -> bool:
        return not self.confident

    @property
    def how(self) -> str:
        """A short explanation for the user, e.g. "read the printed code 'UNL·125/219'"."""
        if self.source == FROM_CODE and self.text is not None:
            return f"read the printed code {self.text.code_text.strip()!r}"
        if self.source == FROM_NAME and self.text is not None:
            return f"read the printed name {self.text.name_text.strip()!r}"
        return "matched by its picture"

    @property
    def show_scores(self) -> bool:
        """Show picture-similarity scores only when the picture decided. When the printed
        code or name decided, a picture score says nothing about how sure the reading is."""
        return self.source == FROM_IMAGE


def scan_photo(
    photo: Image.Image,
    index: Index,
    embedder: ImageEmbedder,
    catalog_db: Path,
    detector: CardDetector,
    reader: CardReader | None = None,
) -> list[ScannedCard]:
    """Find and identify every card. Raises PipelineError if there are none.
    Detections that are probably not cards (NO_CARD_BELOW) are left out.

    Each card is identified by, in this order: its printed code, its printed name,
    its picture. Without a reader only the picture is used.
    """
    detections = detector.detect(photo)
    if not detections:
        raise PipelineError(NO_CARD, PHOTO_TIPS)
    results = identify([detection.crop for detection in detections], index, embedder)
    rgb = np.asarray(photo.convert("RGB"))

    scanned = []
    for detection, result in zip(detections, results):
        card = identify_by_picture(detection, result, catalog_db)
        if reader is not None:
            card = use_printed_text(card, reader, rgb, index, catalog_db)
        scanned.append(card)
    scanned = [card for card in scanned if not is_probably_not_a_card(card)]
    if not scanned:
        raise PipelineError(NO_CARD, PHOTO_TIPS)
    return scanned


def is_probably_not_a_card(card: ScannedCard) -> bool:
    """See NO_CARD_BELOW. Looked up at call time, so tests can change it."""
    read_for_sure = card.source == FROM_CODE or (card.source == FROM_NAME and card.confident)
    return not read_for_sure and card.identification.best.score < NO_CARD_BELOW


def identify_by_picture(detection: Detection, result: Identification, catalog_db: Path) -> ScannedCard:
    """Step 3 of the order, and the starting point: the CLIP picture match."""
    candidate_ids: list[str] = []
    for match in result.matches:
        candidate_ids.extend(match.entry.card_ids)
    details = card_details(catalog_db, candidate_ids)
    return ScannedCard(
        detection=detection,
        identification=result,
        candidates=candidates_for(result, details),
        source=FROM_IMAGE,
        confident=not result.needs_confirmation,
        several_printings=len(result.best.entry.card_ids) > 1,
    )


def use_printed_text(
    card: ScannedCard, reader: CardReader, rgb: np.ndarray, index: Index, catalog_db: Path
) -> ScannedCard:
    """Steps 1 and 2: if the printed code or name can be read, it decides the card."""
    # Reading the tiny code needs a sharper image than the picture match: 3x the usual size.
    big_size = (OUTPUT_SIZE[0] * 3, OUTPUT_SIZE[1] * 3)
    big_card = flatten(rgb, card.detection.corners, big_size)
    # Try the way up the picture match found first, then the other way. If it thought the
    # card was sideways (a battlefield), still try both upright ways: a name that can be
    # read is better evidence than the picture match's guess.
    if card.identification.rotation in (0, 180):
        angles = (card.identification.rotation, 180 - card.identification.rotation)
    else:
        angles = (0, 180)
    corners = card.detection.corners
    card_height = max(float(np.linalg.norm(corners[3] - corners[0])), float(np.linalg.norm(corners[1] - corners[0])))
    text = reader.read(big_card, angles, read_code=card_height >= MIN_CARD_HEIGHT_FOR_CODE)
    card.text = text

    if text.code_card_ids:
        card_ids, source, confident = text.code_card_ids, FROM_CODE, True
    elif text.name_card_ids:
        card_ids = text.name_card_ids
        source = FROM_NAME
        confident = text.name_similarity >= CONFIDENT_NAME_SIMILARITY
    else:
        return card  # nothing readable: keep the picture match

    # Several cards can share a code (normal + promo) or a name (alternate art...): the
    # picture match puts them in order. The code's own order wins ties (promo marker).
    scores = {}
    if card.identification.vector is not None:
        scores = index.card_scores(card.identification.vector, card_ids)
    details = card_details(catalog_db, card_ids)
    candidates = []
    for card_id in card_ids:
        if card_id in details:
            candidates.append(Candidate(details[card_id], scores.get(card_id, 0.0)))
    if source == FROM_NAME:
        candidates.sort(key=lambda candidate: candidate.score, reverse=True)  # most similar picture first
    if not candidates:
        return card

    best_image = candidates[0].card.image_url
    same_picture = [candidate for candidate in candidates if candidate.card.image_url == best_image]
    card.candidates = candidates
    card.source = source
    card.confident = confident
    card.several_printings = len(same_picture) > 1
    return card


def candidates_for(result: Identification, details: dict[str, CardInfo]) -> list[Candidate]:
    """Every printing in the top matches, best first, each listed once."""
    candidates: list[Candidate] = []
    seen: set[str] = set()
    for match in result.matches:
        # One image can belong to several printings (e.g. normal and "(Metal)"): list each.
        for card_id in match.entry.card_ids:
            if card_id in details and card_id not in seen:
                candidates.append(Candidate(details[card_id], match.score))
                seen.add(card_id)
    return candidates


def draw_outlines(photo: Image.Image, cards: list[ScannedCard], max_size: int = 1600) -> Image.Image:
    """A copy of the photo with each found card outlined and numbered (1, 2, 3...), for checking by eye.

    Green outline = confident match, orange = the app is unsure. Shrunk to max_size so it opens quickly.
    """
    picture = photo.copy()
    draw = ImageDraw.Draw(picture)
    line_width = max(4, max(picture.size) // 300)  # thicker lines on bigger photos
    for number, card in enumerate(cards, 1):
        colour = (255, 160, 40) if card.needs_confirmation else (60, 220, 120)
        corners = [(float(x), float(y)) for x, y in card.detection.corners]
        draw.polygon(corners, outline=colour, width=line_width)
        label_position = corners[0]  # the card's top-left corner
        draw.rectangle(
            (label_position[0], label_position[1], label_position[0] + 20 * line_width, label_position[1] + 14 * line_width),
            fill=colour,
        )
        draw.text((label_position[0] + 3 * line_width, label_position[1]), str(number), fill=(0, 0, 0), font_size=12 * line_width)
    picture.thumbnail((max_size, max_size))
    return picture


# A review decides, for each scanned card, which card id to add (None = skip it).
Decisions = list[str | None]


def review_automatically(cards: list[ScannedCard]) -> Decisions:
    """Accept confident matches; skip unsure ones and ones where the printing can't be told apart.

    For scripts and tests. Skipped cards can be added later with an interactive scan.
    """
    decisions: Decisions = []
    for card in cards:
        if card.needs_confirmation or card.several_printings or not card.candidates:
            decisions.append(None)  # a person has to decide: skip it
        else:
            decisions.append(card.candidates[0].card.id)
    return decisions


def review_interactively(
    cards: list[ScannedCard],
    ask: Callable[[str], str],
    show: Callable[[str], None],
    search: Callable[[str], list[CardInfo]],
) -> Decisions:
    """Ask the user about each card. ask/show/search are passed in so tests can fake them."""
    decisions: Decisions = []
    for card_number, card in enumerate(cards, start=1):
        options = card.candidates
        title = f"\nCard {card_number} of {len(cards)}"
        if card.needs_confirmation:
            title += "  (not sure, please check)"
        show(title)
        while True:
            for option_number, option in enumerate(options, start=1):
                # Only the picture match's guesses get a score: search results have none, and when
                # the printed code or name decided the card, a picture score would only confuse.
                is_model_guess = option in card.candidates
                if is_model_guess and card.show_scores:
                    score = f"  {option.score:.2f}"
                else:
                    score = ""
                show(f"  {option_number}. {option.card.label()}{score}")
            answer = ask("Enter = 1, a number = that card, s = skip, or type a name to search: ").strip()
            if answer == "" and options:
                decisions.append(options[0].card.id)
                break
            # A number outside the list isn't caught here: it falls through and is
            # searched as a name, which finds nothing and asks again.
            if answer.isdigit() and 1 <= int(answer) <= len(options):
                decisions.append(options[int(answer) - 1].card.id)
                break
            if answer.lower() == "s":
                decisions.append(None)
                break
            found = search(answer) if answer else []
            if not found:
                show(f"  No card name contains {answer!r}. Try part of the name, e.g. 'jinx'.")
                continue
            options = [Candidate(info, 0.0) for info in found]
            show(f"  Cards matching {answer!r}:")
    return decisions


def save_reviewed_scan(
    con: sqlite3.Connection,
    viewer_id: int,
    owner_id: int,
    photo_bytes: bytes,
    photo_suffix: str,
    scans_dir: Path,
    cards: list[ScannedCard],
    decisions: Decisions,
    catalog_db: Path,
    finishes: list[str] | None = None,
) -> int:
    """Keep a copy of the photo and record the scan; chosen cards are added to the collection.
    finishes: one per card, 'normal' or 'foil' (default: all normal)."""
    if len(decisions) != len(cards):
        raise ValueError("one decision per scanned card is required")
    if finishes is None:
        finishes = ["normal"] * len(cards)
    # Check permission before writing anything, so a refused scan leaves no stray photo behind.
    require(can_edit(con, viewer_id, owner_id), "change this collection")
    photo_file = store_photo(photo_bytes, photo_suffix, scans_dir)
    records = []
    for card, decision, finish in zip(cards, decisions, finishes):
        if card.candidates:
            predicted_id = card.candidates[0].card.id
        else:
            predicted_id = ""  # none of the matches is in the catalog any more
        records.append(
            ScanCardRecord(
                corners=json.dumps(card.detection.corners.round(1).tolist()),  # [[x, y] x4], 0.1 px is plenty
                predicted_id=predicted_id,
                predicted_score=card.identification.best.score,
                chosen_id=decision,
                chosen_finish=finish,
            )
        )
    return save_scan(con, viewer_id, owner_id, photo_file, records, catalog_db)


def store_photo(photo_bytes: bytes, photo_suffix: str, scans_dir: Path) -> str:
    """Keep a copy of the photo in scans_dir, named by its sha256; returns the file name."""
    scans_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(photo_bytes).hexdigest()
    photo_file = scans_dir / (digest + photo_suffix.lower())
    if not photo_file.exists():  # named by content, so the same photo is only stored once
        tmp = photo_file.with_suffix(".tmp")
        tmp.write_bytes(photo_bytes)
        tmp.replace(photo_file)  # only a complete file ever gets the final name
    return photo_file.name
