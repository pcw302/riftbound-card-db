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

import numpy as np
from PIL import Image

from riftbound_card_db.errors import PipelineError
from riftbound_card_db.vision.embed import ImageEmbedder
from riftbound_card_db.vision.index import Entry, Index

ROTATIONS = (0, 90, 180, 270)
TOP_K = 3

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
    upright = []
    for crop in crops:
        if crop.width > crop.height:
            crop = crop.rotate(90, expand=True)
        upright.append(crop)

    # Embed every rotation of every crop in ONE batch (much faster than one call per image).
    # The batch is ordered crop by crop: [crop0 @ 0, crop0 @ 90, crop0 @ 180, crop0 @ 270, crop1 @ 0, ...]
    rotated = []
    for crop in upright:
        for angle in ROTATIONS:
            rotated.append(crop.rotate(angle, expand=True))
    vectors = index.project(embedder.embed(rotated))  # re-mapped by the identification layer, if there is one

    # So the vectors for rotation number r are rows r, r + 4, r + 8, ...: that is vectors[r::4].
    # Each rotation is searched separately: 90/270 among landscape cards, 0/180 among portrait cards.
    rotation_count = len(ROTATIONS)
    results_per_rotation = []  # results_per_rotation[r][crop_number] = top-k list of (entry, score)
    for r, angle in enumerate(ROTATIONS):
        vectors_at_angle = vectors[r::rotation_count]
        sideways = angle in (90, 270)
        results_per_rotation.append(index.nearest(vectors_at_angle, k=TOP_K, landscape=sideways))

    identifications = []
    for crop_number in range(len(upright)):
        # Pick the rotation whose best match scores highest (the first one wins a tie).
        # A rotation can have no matches at all if no card of that shape exists, so skip those.
        best_r = None
        best_score_so_far = 0.0
        for r in range(rotation_count):
            matches_here = results_per_rotation[r][crop_number]
            if not matches_here:
                continue
            best_score_here = matches_here[0][1]
            if best_r is None or best_score_here > best_score_so_far:
                best_r = r
                best_score_so_far = best_score_here
        if best_r is None:
            raise PipelineError("The search index has no cards to compare with.", "Run `uv run riftbound-card-db update`.")
        matches = [Match(entry, score) for entry, score in results_per_rotation[best_r][crop_number]]
        best_vector = vectors[crop_number * rotation_count + best_r]  # the batch layout explained above
        identifications.append(
            Identification(
                matches=matches,
                rotation=ROTATIONS[best_r],
                vector=best_vector,
                confirm_below=confirm_threshold(index),
            )
        )
    return identifications
