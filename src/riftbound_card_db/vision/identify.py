"""Identify cropped photos of single cards against the search index.

A crop arrives upright-ish (step 4's detector turns each card so its long side
is vertical), but we can't know which way up it is: a card may be upside down,
and a landscape battlefield card ends up turned 90 degrees. So every crop is
embedded at 0 and 180 degrees, and also at 90 and 270 unless its upright match is
already strong (SKIP_SIDEWAYS_FROM); the best-scoring rotation wins. Sideways views
only matter for battlefields, so skipping them for a clear upright match halves the
embedding time of most cards.

Turning a portrait crop 90 degrees makes it landscape, so it is only compared
with landscape (battlefield) cards, and 0/180 only with portrait cards.
Without this rule, sideways views of ordinary cards sometimes scored highest
against an unrelated card (found by the benchmark: 4 of 12 misses).
"""

from dataclasses import dataclass

import numpy as np
from PIL import Image

from riftbound_card_db.errors import PipelineError
from riftbound_card_db.vision.embed import ImageEmbedder
from riftbound_card_db.vision.index import Entry, Index

UPRIGHT = (0, 180)  # searched among portrait cards
SIDEWAYS = (90, 270)  # searched among landscape cards (battlefields)
TOP_K = 3
# The sideways search is skipped for a crop whose upright match already scores this much.
# 2026-12-01, simulated photos of all 75 battlefield images (2 seeds): searched upright
# among portrait cards they scored at most 0.36, so they always get the sideways search;
# 92% of portrait cards score 0.55 or more, and their sideways search (half the CLIP work)
# is skipped. Same answers on those photos. Recheck if the identification layer is retrained.
SKIP_SIDEWAYS_FROM = 0.55

# Below this similarity the app asks the user to confirm the match. Both values were
# chosen from the threshold table of `uv run riftbound-card-db evaluate`: low enough that
# few right matches are flagged, high enough that matches with the wrong card name are.
# The identification layer changes the scale of the scores, so each has its own value.
CONFIRM_BELOW = 0.80  # plain CLIP: flags every wrong-name match and about 24% of right ones
CONFIRM_BELOW_WITH_LAYER = 0.50  # with the layer: flags the wrong-name match and about 4% of right ones


def confirm_threshold(index: Index) -> float:
    """The confirmation threshold that fits how this index compares pictures."""
    if index.head is None:
        return CONFIRM_BELOW
    return CONFIRM_BELOW_WITH_LAYER


@dataclass
class Match:
    entry: Entry  # an official image; entry.card_ids lists every card printed with it
    score: float  # cosine similarity, 1.0 = identical


@dataclass
class Identification:
    matches: list[Match]  # best first, TOP_K long
    rotation: int  # degrees the crop was turned to get the best match
    # The crop's CLIP vector at that rotation. Kept so other cards can be scored against it
    # later (when the card's printed name narrows the choice to a few printings).
    vector: np.ndarray | None = None
    confirm_below: float = CONFIRM_BELOW  # see confirm_threshold()

    @property
    def best(self) -> Match:
        return self.matches[0]

    @property
    def needs_confirmation(self) -> bool:
        return self.best.score < self.confirm_below


def identify(crops: list[Image.Image], index: Index, embedder: ImageEmbedder) -> list[Identification]:
    """Return one Identification per crop, in the same order."""
    if not crops:
        return []
    # Stand every crop on its short side first, so 0/180 really means "portrait".
    upright = [crop.rotate(90, expand=True) if crop.width > crop.height else crop for crop in crops]
    # Per crop, the best so far: (score, rotation, matches, vector), or None.
    best: list[tuple[float, int, list[tuple[Entry, float]], np.ndarray] | None] = [None] * len(upright)

    def search(numbers: list[int], angles: tuple[int, int]) -> None:
        """Embed crops `numbers` at both `angles` in ONE batch (much faster than one call per
        image) and keep each crop's best match. The batch is ordered crop by crop:
        [crop a @ angle 1, crop a @ angle 2, crop b @ angle 1, ...], so angle j's vectors
        are rows j, j + 2, j + 4, ...: vectors[j::2]."""
        if not numbers:
            return
        images = [upright[n].rotate(angle, expand=True) for n in numbers for angle in angles]
        vectors = index.project(embedder.embed(images))  # re-mapped by the identification layer, if there is one
        for j, angle in enumerate(angles):
            vectors_at_angle = vectors[j::len(angles)]
            found = index.nearest(vectors_at_angle, k=TOP_K, landscape=angle in SIDEWAYS)
            for n, matches, vector in zip(numbers, found, vectors_at_angle):
                # A rotation can have no matches at all if no card of that shape exists.
                # Strictly higher wins, so the first rotation tried wins a tie.
                current = best[n]
                if matches and (current is None or matches[0][1] > current[0]):
                    best[n] = (matches[0][1], angle, matches, vector)

    search(list(range(len(upright))), UPRIGHT)
    search([n for n, b in enumerate(best) if b is None or b[0] < SKIP_SIDEWAYS_FROM], SIDEWAYS)

    identifications = []
    for b in best:
        if b is None:
            raise PipelineError("The search index has no cards to compare with.", "Run `uv run riftbound-card-db update`.")
        score, rotation, matches, vector = b
        identifications.append(
            Identification(
                matches=[Match(entry, s) for entry, s in matches],
                rotation=rotation,
                vector=vector,
                confirm_below=confirm_threshold(index),
            )
        )
    return identifications
