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
image match. This module only reads; catalog/match.py says which cards the text
means, and collection/scan.py combines the results.

The OCR engine is RapidOCR (PaddleOCR's models run with onnxruntime): it
installs with uv, works offline (the models come with the package) and runs on CPU.
"""

from dataclasses import dataclass
from typing import Protocol

import numpy as np
from PIL import Image

from riftbound_card_db.catalog.match import CardMatcher

# Where the text is on an upright portrait card, as fractions of its width/height.
CODE_AREA = (0.0, 0.94, 0.5, 1.0)  # left, top, right, bottom: the bottom-left corner
NAME_AREA = (0.0, 0.42, 1.0, 0.72)  # the middle band, where the title bar is on every card type
# If no text is found in NAME_AREA (text *detection* fails on blurry photos), read these thin
# strips directly instead: the title sits in one of them on most card types.
NAME_STRIPS = [(0.05, 0.52, 0.8, 0.59), (0.05, 0.55, 0.8, 0.62), (0.05, 0.58, 0.8, 0.65)]
DETECT_MIN_SIDE = 160  # the OCR text finder only enlarges areas whose short side is below this (px)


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


def crop_area(card: Image.Image, area: tuple[float, float, float, float]) -> Image.Image:
    left, top, right, bottom = area
    return card.crop((int(card.width * left), int(card.height * top), int(card.width * right), int(card.height * bottom)))


class CardTextReader:
    """Loads the OCR models once; call read() for each card. `matcher` turns the text
    read into catalog cards (catalog/match.py)."""

    def __init__(self, matcher: CardMatcher) -> None:
        from rapidocr import RapidOCR  # imported here: only needed when cards are actually read

        # Only real errors: by default it logs every model it loads, and a warning for every
        # area where it finds no text (which is normal here).
        # Det.limit_*: by default the text finder enlarges every image until its SHORT side is
        # 736 px, so the 94 px-tall code strip became ~4370x736 and took ~1.1 s per card. Only
        # enlarging below 160 px read the same codes ~4x faster (measured on real phone photos).
        self.engine = RapidOCR(
            params={"Global.log_level": "error", "Det.limit_type": "min", "Det.limit_side_len": DETECT_MIN_SIDE}
        )
        self.matcher = matcher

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

        `angles` are the ways up to try, most likely first (scan_photo passes the one the
        picture match chose first). read_code=False skips the code (pointless when the card
        is too small in the photo for its code to be readable). Following the agreed order,
        the name is only read when the code couldn't be.

        Only the cheap title strips are tried every way up. The code and the middle band
        need RapidOCR's text finder (about 0.12 s each, against 0.015 s for a strip), and
        on every photo measured (2026-12-01: 32 cards and false finds on 7 photos) the
        second way up never read a code or a band name, while costing two of those slow
        passes whenever the first failed (foil cards, false finds).
        """
        first = card.rotate(angles[0])
        if read_code:
            code_text = " ".join(self.ocr_lines(crop_area(first, CODE_AREA)))
            code_ids = self.matcher.cards_for_code(code_text)
            if code_ids:
                return CardText(code_ids, [], code_text, "", 0.0)

        # The middle band: find its text lines and match them to catalog names.
        name_ids, name_text, similarity = self.matcher.cards_for_name_fragment(
            self.ocr_lines(crop_area(first, NAME_AREA)))
        if name_ids:
            return CardText([], name_ids, "", name_text, similarity)
        best_similarity = similarity
        for angle in angles:
            # Finding text often fails on blurry photos: read the likely title strips directly.
            upright = first if angle == angles[0] else card.rotate(angle)
            strip_lines = []
            for strip in NAME_STRIPS:
                strip_lines.extend(self.ocr_lines(crop_area(upright, strip), find_text_first=False))
            name_ids, name_text, similarity = self.matcher.cards_for_name_fragment(strip_lines)
            if name_ids:
                return CardText([], name_ids, "", name_text, similarity)
            best_similarity = max(best_similarity, similarity)
        return CardText([], [], "", "", best_similarity)
