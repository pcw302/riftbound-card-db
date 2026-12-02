"""Where card pictures load from (web/pictures.py): Riot's CDN, or this app's own copies."""

from pathlib import Path

import pytest

from riftbound_card_db.catalog.images import image_file_name, thumb_folder
from riftbound_card_db.catalog.lookup import CardInfo
from riftbound_card_db.web.pictures import FULL_BOX, GRID_BOX, Pictures, riot_resized

RIOT_URL = "https://cmsassets.rgpub.io/sanity/images/dsfx7636/game_data_live/abc123-744x1039.png?accountingTag=RB"
OTHER_URL = "https://rifthunt.com/img/cards/rad-168-star.webp"


def card(image_url: str) -> CardInfo:
    return CardInfo("c1", "Jinx - Rebel", "OGN", 1, "Rare", "Unit", image_url, ("Fury",))


@pytest.fixture
def folders(tmp_path: Path) -> tuple[Path, Path]:
    return tmp_path / "images", tmp_path / "thumbs"


def download(folders: tuple[Path, Path], url: str, thumb: bool) -> str:
    """Pretend `update` downloaded the picture (and made its thumbnail); returns its file name."""
    images, thumbs = folders
    name = image_file_name(url)
    images.mkdir(exist_ok=True)
    (images / name).write_bytes(b"jpeg")
    if thumb:
        thumb_folder(thumbs).mkdir(parents=True, exist_ok=True)
        (thumb_folder(thumbs) / name).write_bytes(b"jpeg")
    return name


def test_riot_resized_keeps_the_path_and_asks_for_a_jpeg_in_a_box() -> None:
    assert riot_resized(RIOT_URL, 363) == (
        "https://cmsassets.rgpub.io/sanity/images/dsfx7636/game_data_live/abc123-744x1039.png"
        "?accountingTag=RB&w=363&h=363&fit=max&fm=jpg&q=80"
    )


def test_riot_pictures_come_from_riots_cdn_even_if_not_downloaded(folders: tuple[Path, Path]) -> None:
    pictures = Pictures(*folders, from_riot=True)
    assert pictures.grid(card(RIOT_URL)) == riot_resized(RIOT_URL, GRID_BOX)
    assert pictures.full(card(RIOT_URL)) == riot_resized(RIOT_URL, FULL_BOX)


def test_other_sites_pictures_are_served_from_data(folders: tuple[Path, Path]) -> None:
    """RiftHunt's pictures are never loaded from RiftHunt: our own copies, like before."""
    pictures = Pictures(*folders, from_riot=True)
    assert pictures.grid(card(OTHER_URL)) is None  # not downloaded: the tile shows the name
    name = download(folders, OTHER_URL, thumb=True)
    assert pictures.grid(card(OTHER_URL)) == f"/thumbs/{thumb_folder(folders[1]).name}/{name}"
    assert pictures.full(card(OTHER_URL)) == f"/images/{name}"


def test_switched_off_every_picture_is_served_from_data(folders: tuple[Path, Path]) -> None:
    pictures = Pictures(*folders, from_riot=False)
    name = download(folders, RIOT_URL, thumb=False)
    # No thumbnail made yet: grids fall back to the full image.
    assert pictures.grid(card(RIOT_URL)) == f"/images/{name}"
    assert pictures.full(card(RIOT_URL)) == f"/images/{name}"
