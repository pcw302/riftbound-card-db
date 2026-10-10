"""Identify cropped photos of single cards against the search index.

A crop arrives upright-ish (step 4's detector turns each card so its long side
is vertical), but we can't know which way up it is: a card may be upside down,
and a landscape battlefield card ends up turned 90 degrees. So every crop is
embedded at 0/90/180/270 degrees and the best-scoring rotation wins. That costs
4x the embedding time, which is still well under a second per card on CPU.

Turning a portrait crop 90 degrees makes it landscape, so it is only compared
with landscape (battlefield) cards, and 0/180 only with portrait cards.
Without this rule, sideways views of ordinary cards sometimes scored highest
against an unrelated card (found by the benchmark: 4 of 12 misses).
"""

from dataclasses import dataclass

from PIL import Image

from riftbound_card_db.vision.embed import ImageEmbedder
from riftbound_card_db.vision.index import Entry, Index

ROTATIONS = (0, 90, 180, 270)
TOP_K = 3

# Below this cosine similarity the app asks the user to confirm the match.
# Chosen from `uv run riftbound-card-db evaluate` (see README § Accuracy):
# most wrong matches score below it, most right ones above.
CONFIRM_BELOW = 0.80


@dataclass
class Match:
    entry: Entry  # an official image; entry.card_ids lists every card printed with it
    score: float  # cosine similarity, 1.0 = identical


@dataclass
class Identification:
    matches: list[Match]  # best first, TOP_K long
    rotation: int  # degrees the crop was turned to get the best match

    @property
    def best(self) -> Match:
        return self.matches[0]

    @property
    def needs_confirmation(self) -> bool:
        return self.best.score < CONFIRM_BELOW


def identify(crops: list[Image.Image], index: Index, embedder: ImageEmbedder) -> list[Identification]:
    """Return one Identification per crop, in the same order."""
    if not crops:
        return []
    # Stand every crop on its short side first, so 0/180 really means "portrait".
    crops = [crop.rotate(90, expand=True) if crop.width > crop.height else crop for crop in crops]
    # One batch with every rotation of every crop: [crop0@0, crop0@90, ..., crop1@0, ...]
    rotated = [crop.rotate(angle, expand=True) for crop in crops for angle in ROTATIONS]
    vectors = embedder.embed(rotated)
    n = len(ROTATIONS)
    # Results per rotation, each searched among cards of the matching shape.
    by_rotation = {
        r: index.nearest(vectors[r::n], k=TOP_K, landscape=ROTATIONS[r] in (90, 270)) for r in range(n)
    }

    identifications = []
    for i in range(len(crops)):
        per_rotation = [by_rotation[r][i] for r in range(n)]
        best_r = max(range(n), key=lambda r: per_rotation[r][0][1])
        matches = [Match(entry, score) for entry, score in per_rotation[best_r]]
        identifications.append(Identification(matches=matches, rotation=ROTATIONS[best_r]))
    return identifications
