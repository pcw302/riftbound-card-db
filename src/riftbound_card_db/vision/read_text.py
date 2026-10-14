"""Read the text printed on a card: its collector code, and its name.

Every Riftbound card prints a collector code in its bottom-left corner, e.g.
"UNL · 125/219" (set, number in the set, cards in the set). It matches the
catalog's riftbound_id ("unl-125-219") exactly, so reading it identifies the
card with no guessing. The "/219" also works as a check: a misread number
almost never forms a code that exists.

The code is tiny, so it's only readable on decent photos (a phone photo of a
few cards). The card's name is printed much bigger, so it can still be read on
blurry or low-resolution images, and is matched (forgivingly) to catalog names.

identify order (decided with the user): code first, then name, then the CLIP
image match. This module only reads; collection/scan.py combines the results.

The OCR engine is RapidOCR (PaddleOCR's models run with onnxruntime): it
installs with uv, works offline (the models come with the package) and runs on CPU.
"""

import difflib
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import numpy as np
from PIL import Image

# Where the text is on an upright portrait card, as fractions of its width/height.
CODE_AREA = (0.0, 0.94, 0.5, 1.0)  # left, top, right, bottom: the bottom-left corner
NAME_AREA = (0.0, 0.42, 1.0, 0.72)  # the middle band, where the title bar is on every card type
# If no text is found in NAME_AREA (text *detection* fails on blurry photos), read these thin
# strips directly instead: the title sits in one of them on most card types.
NAME_STRIPS = [(0.05, 0.52, 0.8, 0.59), (0.05, 0.55, 0.8, 0.62), (0.05, 0.58, 0.8, 0.65)]
DETECT_MIN_SIDE = 160  # the OCR text finder only enlarges areas whose short side is below this (px)
MIN_NAME_SIMILARITY = 0.8 # how close OCR text must be to a catalog name (1.0 = identical)
MIN_NAME_LENGTH = 4  # shorter text (e.g. "A") matches too many things to be useful
# Short OCR fragments match names by accident ("hunr" is 0.8 similar to "Hunter"), so
# text with fewer letters than this must match a name exactly.
EXACT_MATCH_BELOW_LENGTH = 6

# "UNL·125/219", "SFD D-130/221", "OGN • 007a/298": a set code, a number (maybe with a
# letter or * for special printings), a slash, and the set's total.
CODE_PATTERN = re.compile(r"([A-Z]{2,4})[^A-Z0-9]*(?:[A-Z][^A-Z0-9]*)?(\d{1,3}[A-Z*]?)\s*/\s*(\d{1,3})")


@dataclass
class CardText:
    code_card_ids: list[str]  # cards whose printed code was read (empty if not readable)
    name_card_ids: list[str]  # cards whose name was read (empty if not readable)
    code_text: str  # what OCR saw, for explaining results
    name_text: str
    name_similarity: float  # 0..1, how well name_text matched the catalog name


class CardReader(Protocol):
    """Anything that can read a card's text. The real one is CardTextReader below;
    tests use a fake so they don't need the OCR models."""

    def read(self, card: Image.Image, angles: tuple[int, ...] = (0, 180), read_code: bool = True) -> CardText: ...


def normalise(text: str) -> str:
    """Lowercase letters only: "Ava Achjever!" -> "avaachjever". OCR often drops or adds spaces."""
    return "".join(character for character in text.lower() if character.isalpha())


def name_keys(name: str) -> list[str]:
    """The ways a catalog name can appear printed on the card.

    "Anivia - Primal" prints "Anivia" big (and "Primal" small), "Ahri, Inquisitive"
    prints "Ahri", "Treasure Hunter (Metal)" prints "Treasure Hunter".
    """
    without_printing = name.split(" (")[0]
    keys = [without_printing]
    for separator in (" - ", ", "):
        if separator in without_printing:
            keys.append(without_printing.split(separator)[0])  # the champion's name
            keys.append(without_printing.split(separator)[1])  # the subtitle
    return [normalise(key) for key in keys if len(normalise(key)) >= MIN_NAME_LENGTH]


class CatalogText:
    """The catalog's codes and names, loaded once, for matching what OCR reads."""

    def __init__(self, catalog_db: Path) -> None:
        con = sqlite3.connect(catalog_db)
        try:
            rows = con.execute("SELECT id, riftbound_id, name FROM cards").fetchall()
        finally:
            con.close()
        self.ids_by_code: dict[str, list[str]] = {}
        self.ids_by_name_key: dict[str, list[str]] = {}
        for card_id, riftbound_id, name in rows:
            self.ids_by_code.setdefault(riftbound_id, []).append(card_id)
            for key in name_keys(name):
                self.ids_by_name_key.setdefault(key, []).append(card_id)

    def cards_for_code(self, text: str) -> list[str]:
        """Card ids for a printed code found in `text`; promo printings first if a "P" marker follows."""
        upper = text.upper()
        for match in CODE_PATTERN.finditer(upper):
            set_code, number, total = match.groups()
            number = number.lower()
            digits = number.rstrip("abcdefghijklmnopqrstuvwxyz*")
            number = digits.zfill(3) + number[len(digits):]  # "7a" -> "007a", as in the catalog
            normal = self.ids_by_code.get(f"{set_code.lower()}-{number}-{total}", [])
            promo = self.ids_by_code.get(f"opp-{number}-{total}", []) + self.ids_by_code.get(f"pr-{number}-{total}", [])
            if not normal and not promo:
                continue  # not a real code (probably a misread): try the next match
            after_code = upper[match.end():]
            is_promo = re.match(r"[^A-Z0-9]*P\b", after_code) is not None  # "... 101/166 · P · EN"
            return promo + normal if is_promo else normal + promo
        return []

    def cards_for_name(self, lines: list[str]) -> tuple[list[str], str, float]:
        """The best name match among OCR'd lines: (card ids, the line, similarity 0..1)."""
        best_ids: list[str] = []
        best_line = ""
        best_similarity = 0.0
        for line in lines:
            text = normalise(line)
            if len(text) < MIN_NAME_LENGTH:
                continue
            for key, card_ids in self.ids_by_name_key.items():
                if len(text) < EXACT_MATCH_BELOW_LENGTH and text != key:
                    continue  # a short fragment only counts if it is exactly a name
                similarity = difflib.SequenceMatcher(None, text, key).ratio()
                if similarity > best_similarity:
                    best_ids, best_line, best_similarity = card_ids, line, similarity
        if best_similarity < MIN_NAME_SIMILARITY:
            return [], "", best_similarity
        return best_ids, best_line, best_similarity


def crop_area(card: Image.Image, area: tuple[float, float, float, float]) -> Image.Image:
    left, top, right, bottom = area
    return card.crop((int(card.width * left), int(card.height * top), int(card.width * right), int(card.height * bottom)))


class CardTextReader:
    """Loads the OCR models once; call read() for each card."""

    def __init__(self, catalog_db: Path) -> None:
        from rapidocr import RapidOCR  # imported here: only needed when cards are actually read

        # Only real errors: by default it logs every model it loads, and a warning for every
        # area where it finds no text (which is normal here).
        # Det.limit_*: by default the text finder enlarges every image until its SHORT side is
        # 736 px, so the 94 px-tall code strip became ~4370x736 and took ~1.1 s per card. Only
        # enlarging below 160 px read the same codes ~4x faster (measured on real phone photos).
        self.engine = RapidOCR(
            params={"Global.log_level": "error", "Det.limit_type": "min", "Det.limit_side_len": DETECT_MIN_SIDE}
        )
        self.catalog = CatalogText(catalog_db)

    def ocr_lines(self, image: Image.Image, find_text_first: bool = True) -> list[str]:
        """The text lines OCR reads in `image`.

        find_text_first=True: first *find* where text is, then read each piece (for an
        area with several lines). False: read the whole image as one line (for a thin strip).
        """
        # RapidOCR expects OpenCV's colour order (BGR), so the RGB channels are reversed.
        bgr = np.ascontiguousarray(np.asarray(image.convert("RGB"))[:, :, ::-1])
        result = self.engine(bgr, use_det=find_text_first, use_cls=False)
        texts = getattr(result, "txts", None)  # None (or missing) when nothing was read
        if not texts:
            return []
        return [str(text) for text in texts]

    def read(self, card: Image.Image, angles: tuple[int, ...] = (0, 180), read_code: bool = True) -> CardText:
        """Read a flattened card image (portrait; bigger is better for the code).

        `angles` are the ways up to try, most likely first; reading stops at the first
        success. read_code=False skips the code (pointless when the card is too small
        in the photo for its code to be readable). Following the agreed order, the name
        is only read when the code couldn't be.
        """
        if read_code:
            for angle in angles:
                upright = card.rotate(angle)
                code_text = " ".join(self.ocr_lines(crop_area(upright, CODE_AREA)))
                code_ids = self.catalog.cards_for_code(code_text)
                if code_ids:
                    return CardText(code_ids, [], code_text, "", 0.0)

        best_similarity = 0.0
        for angle in angles:
            upright = card.rotate(angle)
            # First: find the text lines in the middle band and match them to catalog names.
            lines = self.ocr_lines(crop_area(upright, NAME_AREA))
            name_ids, name_text, similarity = self.catalog.cards_for_name(lines)
            if not name_ids:
                # Finding text often fails on blurry photos: read the likely title strips directly.
                strip_lines = []
                for strip in NAME_STRIPS:
                    strip_lines.extend(self.ocr_lines(crop_area(upright, strip), find_text_first=False))
                name_ids, name_text, similarity = self.catalog.cards_for_name(strip_lines)
            if name_ids:
                return CardText([], name_ids, "", name_text, similarity)
            best_similarity = max(best_similarity, similarity)
        return CardText([], [], "", "", best_similarity)
