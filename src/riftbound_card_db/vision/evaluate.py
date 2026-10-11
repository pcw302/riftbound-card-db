"""Measure accuracy on simulated photos (`uv run riftbound-card-db evaluate`).

Two benchmarks: single cards (identification only, below) and whole photos
with several cards (detection + identification, further down).

For a seeded random sample of official images, make one simulated photo each
(vision/synthetic.py), identify it, and compare with the right answer.

Two kinds of "right":
  exact      the predicted image is the true image (right printing)
  same name  the predicted card has the same name as the true card. Showcase,
             signature and alternate-art printings of one card look very much
             alike; getting the name right but the printing wrong is a smaller
             error, and the user will be shown the top-3 to correct it.

The report also says which confirmation threshold would catch how many wrong
matches, which is how the thresholds in identify.py were chosen.
"""

import json
import sqlite3
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from riftbound_card_db.vision.detect import CardDetector, Detection
from riftbound_card_db.vision.embed import ImageEmbedder
from riftbound_card_db.vision.identify import Identification, confirm_threshold, identify
from riftbound_card_db.vision.index import Entry, Index
from riftbound_card_db.vision.synthetic import simulate_photo, simulate_realistic_scene

# Success criteria from the project plan, for identifying single cards.
TARGET_TOP1 = 0.90
TARGET_TOP3 = 0.98
TARGET_SECONDS_PER_CARD = 1.0


@dataclass
class BenchmarkResult:
    seed: int
    samples: int
    top1: float  # exact printing ranked first
    top3: float  # exact printing in the top 3
    same_name_top1: float  # right card name ranked first
    seconds_per_card: float
    confirm_below: float
    correct_flagged: float  # share of right answers the app would still ask to confirm
    wrong_flagged: float  # share of wrong answers the app would ask to confirm (higher is better)
    wrong_name_flagged: float  # same, counting only answers with the wrong card name (the costly mistakes)
    threshold_table: list[tuple[float, float, float]]  # (threshold, correct_flagged, wrong_flagged)
    misses: list[tuple[str, str, float]]  # (true card, predicted card, score)

    def passed(self) -> bool:
        return (
            self.top1 >= TARGET_TOP1
            and self.top3 >= TARGET_TOP3
            and self.seconds_per_card <= TARGET_SECONDS_PER_CARD
        )


def card_names(catalog_db: Path) -> dict[str, str]:
    con = sqlite3.connect(catalog_db)
    try:
        return dict(con.execute("SELECT id, name FROM cards").fetchall())
    finally:
        con.close()


def base_name(name: str) -> str:
    """'Jinx - Loose Cannon (Metal)' -> 'Jinx - Loose Cannon' (printing suffixes removed)."""
    return name.split(" (")[0].strip()


def share(flags: list[bool]) -> float:
    """Share of True values (0-1); 0 for an empty list."""
    if not flags:
        return 0.0
    return float(np.mean(flags))


def share_below(scores: list[float], threshold: float) -> float:
    """Share of scores under the threshold, i.e. answers the app would ask the user to confirm."""
    return share([score < threshold for score in scores])


def same_card_name(predicted: Entry, truth: Entry, names: dict[str, str]) -> bool:
    """Do the two images share a card name (ignoring printing suffixes like '(Metal)')?"""
    predicted_names = {base_name(names[card_id]) for card_id in predicted.card_ids}
    true_names = {base_name(names[card_id]) for card_id in truth.card_ids}
    return len(predicted_names & true_names) > 0


def pass_fail(ok: bool) -> str:
    return "PASS" if ok else "FAIL"


def run_benchmark(
    catalog_db: Path, image_dir: Path, index: Index, embedder: ImageEmbedder, samples: int, seed: int
) -> BenchmarkResult:
    rng = np.random.default_rng(seed)
    # A random sample of different images, sorted so the photos are made in index order.
    sample_size = min(samples, len(index.entries))
    chosen = sorted(rng.choice(len(index.entries), size=sample_size, replace=False))
    truths = [index.entries[i] for i in chosen]

    photos = []
    for entry in truths:
        with Image.open(image_dir / entry.image) as card:
            photos.append(simulate_photo(card, rng))

    start = time.perf_counter()
    results = identify(photos, index, embedder)
    seconds_per_card = (time.perf_counter() - start) / len(photos)

    names = card_names(catalog_db)
    exact: list[bool] = []  # right printing ranked first?
    in_top3: list[bool] = []  # right printing among the top 3?
    right_name: list[bool] = []  # right card name ranked first?
    right_scores: list[float] = []  # best score of each right answer
    wrong_scores: list[float] = []  # best score of each wrong printing
    wrong_name_scores: list[float] = []  # best score of each answer with the wrong card name
    misses: list[tuple[str, str, float]] = []
    for result, truth in zip(results, truths):
        predicted = result.best.entry
        score = result.best.score
        is_exact = predicted.image == truth.image
        has_right_name = same_card_name(predicted, truth, names)
        exact.append(is_exact)
        in_top3.append(any(match.entry.image == truth.image for match in result.matches))
        right_name.append(has_right_name)
        if is_exact:
            right_scores.append(score)
        else:
            wrong_scores.append(score)
            misses.append((names[truth.card_ids[0]], names[predicted.card_ids[0]], round(score, 3)))
        if not has_right_name:
            wrong_name_scores.append(score)

    threshold_table = []
    # Thresholds 0.40, 0.45, ..., 0.90 (arange stops *before* its end value, hence 0.905).
    for threshold in np.arange(0.40, 0.905, 0.05):
        right_flagged = share_below(right_scores, threshold)
        wrong_flagged = share_below(wrong_scores, threshold)
        threshold_table.append((round(threshold, 2), right_flagged, wrong_flagged))

    confirm_below = confirm_threshold(index)
    if wrong_name_scores:
        wrong_name_flagged = share_below(wrong_name_scores, confirm_below)
    else:
        wrong_name_flagged = 1.0  # no answers with the wrong name at all: nothing slipped through

    return BenchmarkResult(
        seed=seed,
        samples=len(truths),
        top1=share(exact),
        top3=share(in_top3),
        same_name_top1=share(right_name),
        seconds_per_card=seconds_per_card,
        confirm_below=confirm_below,
        correct_flagged=share_below(right_scores, confirm_below),
        wrong_flagged=share_below(wrong_scores, confirm_below),
        wrong_name_flagged=wrong_name_flagged,
        threshold_table=threshold_table,
        misses=misses,
    )


def format_report(result: BenchmarkResult) -> str:
    lines = [
        f"Identification benchmark: {result.samples} simulated photos, seed {result.seed}",
        f"  top-1 exact printing   {result.top1:6.1%}   target >= {TARGET_TOP1:.0%}  {pass_fail(result.top1 >= TARGET_TOP1)}",
        f"  top-3 exact printing   {result.top3:6.1%}   target >= {TARGET_TOP3:.0%}  {pass_fail(result.top3 >= TARGET_TOP3)}",
        f"  top-1 right card name  {result.same_name_top1:6.1%}",
        f"  time per card          {result.seconds_per_card:6.2f} s  target <= {TARGET_SECONDS_PER_CARD:.1f} s  "
        f"{pass_fail(result.seconds_per_card <= TARGET_SECONDS_PER_CARD)}",
        f"  confirmation threshold {result.confirm_below:.2f}: asks about {result.wrong_flagged:.0%} of wrong "
        f"matches and {result.correct_flagged:.0%} of right ones",
        f"                         asks about {result.wrong_name_flagged:.0%} of matches with the wrong card name",
        "",
        "  threshold | right answers flagged | wrong answers flagged",
    ]
    for threshold, right_flagged, wrong_flagged in result.threshold_table:
        lines.append(f"     {threshold:.2f}  |        {right_flagged:6.1%}         |        {wrong_flagged:6.1%}")
    if result.misses:
        lines += ["", "  Wrong matches (true card -> predicted, score):"]
        for true_name, predicted_name, score in result.misses:
            lines.append(f"    {true_name} -> {predicted_name} ({score})")
    lines += ["", f"Overall: {pass_fail(result.passed())}"]
    return "\n".join(lines)


# --- Whole-photo benchmark: detection + identification -----------------------
# Uses the realistic simulated photos (playmats, clutter, touching cards). These
# come from the same simulator the AI detector was trained on, with a different
# seed, so they flatter the AI detector somewhat; real photos are the final test.

TARGET_DETECTION_RECALL = 0.95
TARGET_SECONDS_PER_PHOTO = 5.0
BENCHMARK_SEED_OFFSET = 10_000  # keeps benchmark photos different from training photos (seeds 0..)


@dataclass
class SceneResult:
    detector: str
    seed: int
    photos: int
    cards: int
    detection_recall: float  # share of cards that were found
    recall_touching: float  # same, only for cards touching or overlapping another card
    false_detections: int  # things detected that aren't a card
    end_to_end_top1: float  # share of cards found AND identified as the exact printing
    seconds_per_photo: float

    def passed(self) -> bool:
        return self.detection_recall >= TARGET_DETECTION_RECALL and self.seconds_per_photo <= TARGET_SECONDS_PER_PHOTO


MIN_IOU = 0.7  # a detection counts as finding a card if their outlines overlap this much


def iou(a: np.ndarray, b: np.ndarray) -> float:
    """Intersection over union of two convex 4-corner outlines: 1 = identical, 0 = no overlap."""
    # intersectConvexConvex returns (overlap area, overlap outline); only the area is needed.
    intersection, _ = cv2.intersectConvexConvex(a.astype(np.float32), b.astype(np.float32))
    union = float(cv2.contourArea(a)) + float(cv2.contourArea(b)) - intersection
    return float(intersection / union) if union > 0 else 0.0


def matching_truth(corners: np.ndarray, truths: list[np.ndarray]) -> int | None:
    """Index of the true card this detection outlines, or None if it overlaps no card well enough.

    Overlap rather than "centre inside the card", so that cutting out only part
    of a card (e.g. just its artwork) doesn't count as finding it.
    """
    if not truths:
        return None
    overlaps = [iou(corners, truth) for truth in truths]
    best = int(np.argmax(overlaps))
    return best if overlaps[best] >= MIN_IOU else None


def touching(card_number: int, truths: list[np.ndarray]) -> bool:
    """Does this card touch or overlap another card? (Grown by 3% so near-touching counts.)"""
    card = truths[card_number]
    centre = card.mean(axis=0)
    # Move each corner 3% further away from the centre.
    grown = (card - centre) * 1.03 + centre
    for other_number, other in enumerate(truths):
        if other_number != card_number and iou(grown, other) > 0:
            return True
    return False


def score_photo(
    detections: list[Detection], results: list[Identification], true_corners: list[np.ndarray], true_entries: list[Entry]
) -> tuple[list[bool], list[bool], int]:
    """For each card really in the photo: was it found, and identified as the right printing?
    Also counts the detections that match no card (or a card already found)."""
    found = [False] * len(true_corners)
    right = [False] * len(true_corners)
    false_detections = 0
    for detection, result in zip(detections, results):
        card_number = matching_truth(detection.corners, true_corners)
        if card_number is None or found[card_number]:
            false_detections += 1  # not a card, or a second outline of the same card
            continue
        found[card_number] = True
        right[card_number] = result.best.entry.image == true_entries[card_number].image
    return found, right, false_detections


def run_scene_benchmark(
    image_dir: Path, index: Index, embedder: ImageEmbedder, detector: CardDetector, photos: int, seed: int
) -> SceneResult:
    rng = np.random.default_rng(BENCHMARK_SEED_OFFSET + seed)
    found_all: list[bool] = []
    found_touching: list[bool] = []
    correct: list[bool] = []
    false_detections = 0
    seconds = 0.0
    for _ in range(photos):
        card_count = int(rng.integers(2, 9))  # 2-8 cards per photo
        chosen = rng.choice(len(index.entries), size=card_count, replace=False)
        requested = [index.entries[int(i)] for i in chosen]
        cards = []
        for entry in requested:
            with Image.open(image_dir / entry.image) as card:
                cards.append(card.convert("RGB"))
        scene, true_corners, kept = simulate_realistic_scene(cards, rng)
        placed_entries = [requested[k] for k in kept]  # the cards that made it into the photo

        start = time.perf_counter()
        detections = detector.detect(scene)
        results = identify([detection.crop for detection in detections], index, embedder)
        seconds += time.perf_counter() - start

        found, right, wrong_outlines = score_photo(detections, results, true_corners, placed_entries)
        false_detections += wrong_outlines
        found_all.extend(found)
        for card_number, was_found in enumerate(found):
            if touching(card_number, true_corners):
                found_touching.append(was_found)
        correct.extend(right)

    return SceneResult(
        detector=detector.name,
        seed=seed,
        photos=photos,
        cards=len(correct),
        detection_recall=share(found_all),
        recall_touching=share(found_touching),
        false_detections=false_detections,
        end_to_end_top1=share(correct),
        seconds_per_photo=seconds / photos,
    )


def format_scene_report(results: list[SceneResult]) -> str:
    """Side-by-side table, one column per detector."""

    def table_row(label: str, values: list[str]) -> str:
        """The label padded to 26 characters, then each value right-aligned in a 14-character column."""
        return f"  {label:<26}" + "".join(value.rjust(14) for value in values)

    first = results[0]
    rows = [
        f"Whole-photo benchmark: {first.photos} realistic simulated photos with {first.cards} cards, seed {first.seed}",
        table_row("detector", [r.detector for r in results]),
        table_row("cards found (>= 95%)", [f"{r.detection_recall:.1%}" for r in results]),
        table_row("  touching another card", [f"{r.recall_touching:.1%}" for r in results]),
        table_row("false detections", [str(r.false_detections) for r in results]),
        table_row("found and identified", [f"{r.end_to_end_top1:.1%}" for r in results]),
        table_row("time per photo (<= 5 s)", [f"{r.seconds_per_photo:.2f} s" for r in results]),
        table_row("result", [pass_fail(r.passed()) for r in results]),
    ]
    return "\n".join(rows)


def save_results(single: BenchmarkResult, scenes: list[SceneResult], out_dir: Path) -> Path:
    """Keep every run's numbers, so changes to the model or settings can be compared."""
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = out_dir / f"{stamp}-seed{single.seed}.json"
    data = {"single_cards": asdict(single), "photos": [asdict(r) for r in scenes]}
    path.write_text(json.dumps(data, indent=1), encoding="utf-8")
    return path
