"""Using a card's printed code and name in the agreed order (code, name, picture).

No OCR model is needed: scan_photo gets a fake reader. Matching the text itself to
cards is tested in test_match.py.
"""

from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from conftest import HalvesEmbedder, fake_card
from riftbound_card_db.collection import scan
from riftbound_card_db.errors import PipelineError
from riftbound_card_db.collection.scan import FROM_CODE, FROM_IMAGE, FROM_NAME, scan_photo
from riftbound_card_db.vision.detect import ClassicDetector
from riftbound_card_db.vision.index import Entry, Index
from riftbound_card_db.vision.read_text import NAME_STRIPS, CardText, CardTextReader
from riftbound_card_db.vision.synthetic import simulate_scene


class FakeReader:
    """Pretends to read the same text from every card."""

    def __init__(self, text: CardText) -> None:
        self.text = text
        self.calls = 0

    def read(self, card: Image.Image, angles: tuple[int, ...] = (0, 180), read_code: bool = True) -> CardText:
        self.calls += 1
        return self.text


@pytest.fixture
def one_card_photo() -> Image.Image:
    photo, _ = simulate_scene([fake_card((200, 40, 40))], np.random.default_rng(3), light_table=True)
    return photo


@pytest.fixture
def index() -> Index:
    """Pictures: c1 and c2 share one (normal + promo), c3 has its own (it is the photographed card)."""
    entries = [Entry("boon.jpg", ["c1", "c2"], False), Entry("anivia.jpg", ["c3"], False)]
    pictures = [fake_card((40, 160, 60)), fake_card((200, 40, 40))]
    return Index(embeddings=HalvesEmbedder().embed(pictures), entries=entries)


def scan_with(photo: Image.Image, index: Index, catalog_db: Path, text: CardText | None) -> list:  # type: ignore[type-arg]
    reader = FakeReader(text) if text is not None else None
    return scan_photo(photo, index, HalvesEmbedder(), catalog_db, ClassicDetector(), reader)


def test_without_reader_the_picture_decides(one_card_photo: Image.Image, index: Index, text_catalog_db: Path) -> None:
    [card] = scan_with(one_card_photo, index, text_catalog_db, None)
    assert card.source == FROM_IMAGE
    assert card.candidates[0].card.id == "c3"


def test_a_card_read_by_code_is_kept_whatever_its_picture_score(
        one_card_photo: Image.Image, index: Index, text_catalog_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scan, "NO_CARD_BELOW", 2.0)  # every picture score is below this
    text = CardText(code_card_ids=["c1", "c2"], name_card_ids=[], code_text="UNL·125/219", name_text="", name_similarity=0)
    [card] = scan_with(one_card_photo, index, text_catalog_db, text)
    assert card.source == FROM_CODE
    with pytest.raises(PipelineError, match="No card was detected"):
        scan_with(one_card_photo, index, text_catalog_db, None)  # the picture alone isn't enough


def test_a_sure_name_is_kept_whatever_its_picture_score(
        one_card_photo: Image.Image, index: Index, text_catalog_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scan, "NO_CARD_BELOW", 2.0)  # every picture score is below this
    text = CardText(code_card_ids=[], name_card_ids=["c3"], code_text="", name_text="Anivia", name_similarity=1.0)
    [card] = scan_with(one_card_photo, index, text_catalog_db, text)
    assert card.source == FROM_NAME and card.confident


def test_an_unsure_name_does_not_rescue_a_low_picture_score(
        one_card_photo: Image.Image, index: Index, text_catalog_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A tester's photo (2026-12-01): the detector boxed a printed page, its picture scored 0.21,
    and OCR misread "will guide yo..." as 'willaw', which loosely matched Wild Claw (0.86, unsure).
    It was kept as a second card. Only a code or a sure name may outweigh the picture."""
    monkeypatch.setattr(scan, "NO_CARD_BELOW", 2.0)  # every picture score is below this
    text = CardText(code_card_ids=[], name_card_ids=["c3"], code_text="", name_text="willaw", name_similarity=0.86)
    with pytest.raises(PipelineError, match="No card was detected"):
        scan_with(one_card_photo, index, text_catalog_db, text)


def test_code_wins_over_the_picture(one_card_photo: Image.Image, index: Index, text_catalog_db: Path) -> None:
    text = CardText(code_card_ids=["c1", "c2"], name_card_ids=[], code_text="UNL·125/219", name_text="", name_similarity=0)
    [card] = scan_with(one_card_photo, index, text_catalog_db, text)
    assert card.source == FROM_CODE
    assert [candidate.card.id for candidate in card.candidates] == ["c1", "c2"]
    assert card.confident
    assert card.several_printings  # normal and promo share one picture: the user chooses


def test_name_is_used_when_no_code(one_card_photo: Image.Image, index: Index, text_catalog_db: Path) -> None:
    text = CardText(code_card_ids=[], name_card_ids=["c1", "c2"], code_text="", name_text="Lunar Boon", name_similarity=0.95)
    [card] = scan_with(one_card_photo, index, text_catalog_db, text)
    assert card.source == FROM_NAME
    assert {candidate.card.id for candidate in card.candidates} == {"c1", "c2"}
    assert card.confident


def test_poorly_read_name_still_needs_confirmation(one_card_photo: Image.Image, index: Index, text_catalog_db: Path) -> None:
    text = CardText(code_card_ids=[], name_card_ids=["c3"], code_text="", name_text="Anlvia", name_similarity=0.83)
    [card] = scan_with(one_card_photo, index, text_catalog_db, text)
    assert card.source == FROM_NAME
    assert not card.confident


def test_nothing_readable_keeps_the_picture_match(one_card_photo: Image.Image, index: Index, text_catalog_db: Path) -> None:
    text = CardText(code_card_ids=[], name_card_ids=[], code_text="", name_text="", name_similarity=0.3)
    [card] = scan_with(one_card_photo, index, text_catalog_db, text)
    assert card.source == FROM_IMAGE
    assert card.candidates[0].card.id == "c3"



def test_scores_only_shown_for_picture_matches(one_card_photo: Image.Image, index: Index, text_catalog_db: Path) -> None:
    [by_picture] = scan_with(one_card_photo, index, text_catalog_db, None)
    assert by_picture.show_scores
    text = CardText(code_card_ids=[], name_card_ids=["c3"], code_text="", name_text="Anivia", name_similarity=1.0)
    [by_name] = scan_with(one_card_photo, index, text_catalog_db, text)
    assert not by_name.show_scores


class RecordingReader(CardTextReader):
    """The real CardTextReader.read with the OCR step swapped for a recorder, so the order of
    the passes can be checked without loading the OCR models. Nothing is ever read."""

    def __init__(self) -> None:  # no RapidOCR, no catalog
        self.passes: list[str] = []
        self.matcher = self  # type: ignore[assignment]  # answers the two lookups read() makes

    def ocr_lines(self, area: Image.Image, find_text_first: bool = True) -> list[str]:
        self.passes.append("find" if find_text_first else "strip")
        return []

    def cards_for_code(self, text: str) -> list[str]:
        return []

    def cards_for_name_fragment(self, lines: list[str]) -> tuple[list[str], str, float]:
        return [], "", 0.0


def test_slow_passes_are_only_made_the_likely_way_up() -> None:
    """Finding text costs ~0.12 s a pass, reading a strip ~0.015 s; the second way up never
    read a code or band name on the measured photos (read_text.py), so only strips repeat."""
    reader = RecordingReader()
    text = reader.read(fake_card((40, 160, 60)), angles=(0, 180), read_code=True)
    assert text.code_card_ids == [] and text.name_card_ids == []
    strips = ["strip"] * len(NAME_STRIPS)
    assert reader.passes == ["find", "find"] + strips + strips  # code, band, then strips both ways
    reader.passes.clear()
    reader.read(fake_card((40, 160, 60)), angles=(0, 180), read_code=False)
    assert reader.passes == ["find"] + strips + strips
