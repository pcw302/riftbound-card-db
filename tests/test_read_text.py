"""Reading a card's printed code and name, and using them in the agreed order (code, name, picture).

No OCR model is needed: CatalogText is tested with text as OCR would return it, and
scan_photo with a fake reader.
"""

from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from conftest import HalvesEmbedder, fake_card, make_card, write_raw
from riftbound_card_db.catalog.build import build_db
from riftbound_card_db.catalog.checks import validate_raw
from riftbound_card_db.collection.scan import FROM_CODE, FROM_IMAGE, FROM_NAME, scan_photo
from riftbound_card_db.vision.detect import ClassicDetector
from riftbound_card_db.vision.index import Entry, Index
from riftbound_card_db.vision.read_text import CardText, CatalogText, name_keys, normalise
from riftbound_card_db.vision.synthetic import simulate_scene


@pytest.fixture
def catalog_db(tmp_path: Path) -> Path:
    cards = [
        make_card(1, name="Lunar Boon", riftbound_id="unl-125-219", **{"set.set_id": "TST"}),
        # The promo printing: same picture as the normal one, as in the real catalog.
        make_card(2, name="Lunar Boon", riftbound_id="opp-125-219", **{"media.image_url": "https://example.com/c1.png"}),
        make_card(3, name="Anivia - Primal", riftbound_id="ogn-148-298"),
        make_card(4, name="Calm Rune (Alternate Art)", riftbound_id="ogn-042a-298"),
        make_card(5, name="Warwick - Hunter", riftbound_id="ogn-300-298"),
    ]
    path = tmp_path / "catalog.db"
    build_db(validate_raw(write_raw(tmp_path / "raw", cards)), path)
    return path


def test_normalise_and_name_keys() -> None:
    assert normalise("Ava Achjever!") == "avaachjever"
    assert name_keys("Anivia - Primal") == ["aniviaprimal", "anivia", "primal"]
    assert name_keys("Treasure Hunter (Metal)") == ["treasurehunter"]


def test_code_is_read_despite_ocr_noise(catalog_db: Path) -> None:
    catalog = CatalogText(catalog_db)
    assert catalog.cards_for_code("UNL·125/219") == ["c1", "c2"]  # normal printing first
    assert catalog.cards_for_code("UNL D-125 / 219") == ["c1", "c2"]  # stray letters and spaces
    assert catalog.cards_for_code("OGN • 42a/298") == ["c4"]  # number padded to 042a


def test_promo_marker_puts_the_promo_first(catalog_db: Path) -> None:
    assert CatalogText(catalog_db).cards_for_code("UNL·125/219·P·EN") == ["c2", "c1"]


def test_misread_code_matches_nothing(catalog_db: Path) -> None:
    catalog = CatalogText(catalog_db)
    assert catalog.cards_for_code("UNL·125/218") == []  # wrong total: not a real code
    assert catalog.cards_for_code("no code here") == []


def test_name_is_matched_forgivingly(catalog_db: Path) -> None:
    card_ids, line, similarity = CatalogText(catalog_db).cards_for_name(["UNIT", "Lunar Bo0n"])
    assert card_ids == ["c1", "c2"]
    assert line == "Lunar Bo0n"
    assert similarity >= 0.8


def test_short_fragments_must_match_exactly(catalog_db: Path) -> None:
    catalog = CatalogText(catalog_db)
    assert catalog.cards_for_name(["(hu nr)"])[0] == []  # "hunr" is 0.8 similar to "hunter", but too short
    assert catalog.cards_for_name(["Anivia"])[0] == ["c3"]  # 6 letters, exact: fine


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


def test_without_reader_the_picture_decides(one_card_photo: Image.Image, index: Index, catalog_db: Path) -> None:
    [card] = scan_with(one_card_photo, index, catalog_db, None)
    assert card.source == FROM_IMAGE
    assert card.candidates[0].card.id == "c3"


def test_code_wins_over_the_picture(one_card_photo: Image.Image, index: Index, catalog_db: Path) -> None:
    text = CardText(code_card_ids=["c1", "c2"], name_card_ids=[], code_text="UNL·125/219", name_text="", name_similarity=0)
    [card] = scan_with(one_card_photo, index, catalog_db, text)
    assert card.source == FROM_CODE
    assert [candidate.card.id for candidate in card.candidates] == ["c1", "c2"]
    assert card.confident
    assert card.several_printings  # normal and promo share one picture: the user chooses


def test_name_is_used_when_no_code(one_card_photo: Image.Image, index: Index, catalog_db: Path) -> None:
    text = CardText(code_card_ids=[], name_card_ids=["c1", "c2"], code_text="", name_text="Lunar Boon", name_similarity=0.95)
    [card] = scan_with(one_card_photo, index, catalog_db, text)
    assert card.source == FROM_NAME
    assert {candidate.card.id for candidate in card.candidates} == {"c1", "c2"}
    assert card.confident


def test_poorly_read_name_still_needs_confirmation(one_card_photo: Image.Image, index: Index, catalog_db: Path) -> None:
    text = CardText(code_card_ids=[], name_card_ids=["c3"], code_text="", name_text="Anlvia", name_similarity=0.83)
    [card] = scan_with(one_card_photo, index, catalog_db, text)
    assert card.source == FROM_NAME
    assert not card.confident


def test_nothing_readable_keeps_the_picture_match(one_card_photo: Image.Image, index: Index, catalog_db: Path) -> None:
    text = CardText(code_card_ids=[], name_card_ids=[], code_text="", name_text="", name_similarity=0.3)
    [card] = scan_with(one_card_photo, index, catalog_db, text)
    assert card.source == FROM_IMAGE
    assert card.candidates[0].card.id == "c3"



def test_scores_only_shown_for_picture_matches(one_card_photo: Image.Image, index: Index, catalog_db: Path) -> None:
    [by_picture] = scan_with(one_card_photo, index, catalog_db, None)
    assert by_picture.show_scores
    text = CardText(code_card_ids=[], name_card_ids=["c3"], code_text="", name_text="Anivia", name_similarity=1.0)
    [by_name] = scan_with(one_card_photo, index, catalog_db, text)
    assert not by_name.show_scores
