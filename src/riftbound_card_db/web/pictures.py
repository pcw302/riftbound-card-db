"""Where the browser loads each card picture from: Riot's image CDN, or this app's own copies.

Most card pictures (1,534 of 1,555 on 2026-12-02) come from Riot's CDN (cmsassets.rgpub.io),
which resizes a picture when asked (`?w=..&h=..&fit=max&fm=jpg`). Loading pictures from
there means this computer's home upload line sends no card pictures at all, and Riot's
CDN keeps copies close to every visitor. Chosen with the user on 2026-12-02 instead of
publishing the pictures on GitHub Pages, which would have meant a public bulk copy of
Riot's art (see .gitignore: the pictures aren't ours to publish).

The sizes match our own copies (catalog/images.py), checked on 2026-12-02: a grid picture
fits a 363 px box (portrait 260x363, landscape 363x260, like data/thumbs/260/), a full
picture a 520 px box (372x520, like data/images/).

Pictures from anywhere else (the RiftHunt cards) are always served from data/. Setting
IMAGES_FROM_RIOT=false in .env serves every picture from data/ again, e.g. if Riot ever
changes its links.
"""

from dataclasses import dataclass
from pathlib import Path

from riftbound_card_db.catalog.images import image_file_name, thumb_folder
from riftbound_card_db.catalog.lookup import CardInfo

RIOT_CDN = "https://cmsassets.rgpub.io/"
GRID_BOX = 363  # px: a 260 px short side, like our thumbnails
FULL_BOX = 520  # px: like our downloaded images (images.MAX_SIZE)
JPEG_QUALITY = 80


def riot_resized(image_url: str, box: int) -> str:
    """Riot's CDN address for the picture shrunk to fit a box x box square, as a JPEG.
    fit=max keeps the card's shape; accountingTag=RB is in every catalog link, so it's kept."""
    base = image_url.split("?", 1)[0]
    return f"{base}?accountingTag=RB&w={box}&h={box}&fit=max&fm=jpg&q={JPEG_QUALITY}"


@dataclass(frozen=True)
class Pictures:
    images_dir: Path  # data/images/, served at /images/
    thumbs_dir: Path  # data/thumbs/, served at /thumbs/
    from_riot: bool  # IMAGES_FROM_RIOT in .env

    def grid(self, card: CardInfo) -> str | None:
        """The small picture for card grids, or None if there is none (the tile shows the name)."""
        if self.from_riot and card.image_url.startswith(RIOT_CDN):
            return riot_resized(card.image_url, GRID_BOX)
        image = image_file_name(card.image_url)
        folder = thumb_folder(self.thumbs_dir)
        if (folder / image).is_file():
            return f"/thumbs/{folder.name}/{image}"
        return self.local_full(image)

    def full(self, card: CardInfo) -> str | None:
        """The big picture for the card page and review pages, or None if there is none."""
        if self.from_riot and card.image_url.startswith(RIOT_CDN):
            return riot_resized(card.image_url, FULL_BOX)
        return self.local_full(image_file_name(card.image_url))

    def local_full(self, image: str) -> str | None:
        """Our own downloaded copy, if `update` has downloaded it."""
        return f"/images/{image}" if (self.images_dir / image).is_file() else None
