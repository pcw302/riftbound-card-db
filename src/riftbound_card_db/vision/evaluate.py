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
matches, which is how CONFIRM_BELOW in identify.py was chosen.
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

from riftbound_card_db.vision.detect import CardDetector
from riftbound_card_db.vision.embed import ImageEmbedder
from riftbound_card_db.vision.identify import CONFIRM_BELOW, identify
from riftbound_card_db.vision.index import Index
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
    return float(np.mean(flags)) if flags else 0.0


def run_benchmark(
    catalog_db: Path, image_dir: Path, index: Index, embedder: ImageEmbedder, samples: int, seed: int
) -> BenchmarkResult:
    rng = np.random.default_rng(seed)
    chosen = sorted(rng.choice(len(index.entries), size=min(samples, len(index.entries)), replace=False))
    truths = [index.entries[i] for i in chosen]

    photos = []
    for entry in truths:
        with Image.open(image_dir / entry.image) as card:
            photos.append(simulate_photo(card, rng))

    start = time.perf_counter()
    results = identify(photos, index, embedder)
    seconds_per_card = (time.perf_counter() - start) / len(photos)

    names = card_names(catalog_db)
    exact = [r.best.entry.image == t.image for r, t in zip(results, truths)]
    top3 = [any(m.entry.image == t.image for m in r.matches) for r, t in zip(results, truths)]
    same_name = [
        bool({base_name(names[c]) for c in r.best.entry.card_ids} & {base_name(names[c]) for c in t.card_ids})
        for r, t in zip(results, truths)
    ]
    right_scores = [r.best.score for r, ok in zip(results, exact) if ok]
    wrong_name_scores = [r.best.score for r, ok in zip(results, same_name) if not ok]
    wrong_scores = [r.best.score for r, ok in zip(results, exact) if not ok]

    table = [
        (round(t, 2), share([s < t for s in right_scores]), share([s < t for s in wrong_scores]))
        for t in np.arange(0.70, 0.905, 0.02)
    ]
    misses = [
        (names[t.card_ids[0]], names[r.best.entry.card_ids[0]], round(r.best.score, 3))
        for r, t, ok in zip(results, truths, exact)
        if not ok
    ]
    return BenchmarkResult(
        seed=seed,
        samples=len(truths),
        top1=share(exact),
        top3=share(top3),
        same_name_top1=share(same_name),
        seconds_per_card=seconds_per_card,
        confirm_below=CONFIRM_BELOW,
        correct_flagged=share([s < CONFIRM_BELOW for s in right_scores]),
        wrong_flagged=share([s < CONFIRM_BELOW for s in wrong_scores]),
        wrong_name_flagged=share([s < CONFIRM_BELOW for s in wrong_name_scores]) if wrong_name_scores else 1.0,
        threshold_table=table,
        misses=misses,
    )


def format_report(result: BenchmarkResult) -> str:
    def mark(ok: bool) -> str:
        return "PASS" if ok else "FAIL"

    lines = [
        f"Identification benchmark: {result.samples} simulated photos, seed {result.seed}",
        f"  top-1 exact printing   {result.top1:6.1%}   target >= {TARGET_TOP1:.0%}  {mark(result.top1 >= TARGET_TOP1)}",
        f"  top-3 exact printing   {result.top3:6.1%}   target >= {TARGET_TOP3:.0%}  {mark(result.top3 >= TARGET_TOP3)}",
        f"  top-1 right card name  {result.same_name_top1:6.1%}",
        f"  time per card          {result.seconds_per_card:6.2f} s  target <= {TARGET_SECONDS_PER_CARD:.1f} s  "
        f"{mark(result.seconds_per_card <= TARGET_SECONDS_PER_CARD)}",
        f"  confirmation threshold {result.confirm_below:.2f}: asks about {result.wrong_flagged:.0%} of wrong "
        f"matches and {result.correct_flagged:.0%} of right ones",
        f"                         asks about {result.wrong_name_flagged:.0%} of matches with the wrong card name",
        "",
        "  threshold | right answers flagged | wrong answers flagged",
    ]
    lines += [f"     {t:.2f}  |        {c:6.1%}         |        {w:6.1%}" for t, c, w in result.threshold_table]
    if result.misses:
        lines += ["", "  Wrong matches (true card -> predicted, score):"]
        lines += [f"    {true} -> {pred} ({score})" for true, pred, score in result.misses]
    lines += ["", f"Overall: {mark(result.passed())}"]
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


def touching(i: int, truths: list[np.ndarray]) -> bool:
    """Does card i touch or overlap another card? (Grown by 3% so near-touching counts.)"""
    centre = truths[i].mean(axis=0)
    grown = (truths[i] - centre) * 1.03 + centre
    return any(iou(grown, other) > 0 for j, other in enumerate(truths) if j != i)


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
        chosen = rng.choice(len(index.entries), size=int(rng.integers(2, 9)), replace=False)
        requested = [index.entries[int(i)] for i in chosen]
        cards = []
        for entry in requested:
            with Image.open(image_dir / entry.image) as card:
                cards.append(card.convert("RGB"))
        scene, true_corners, kept = simulate_realistic_scene(cards, rng)
        truths_entries = [requested[k] for k in kept]

        start = time.perf_counter()
        detections = detector.detect(scene)
        results = identify([d.crop for d in detections], index, embedder)
        seconds += time.perf_counter() - start

        found = [False] * len(true_corners)
        right = [False] * len(true_corners)
        for detection, result in zip(detections, results):
            i = matching_truth(detection.corners, true_corners)
            if i is None or found[i]:
                false_detections += 1
                continue
            found[i] = True
            right[i] = result.best.entry.image == truths_entries[i].image
        found_all.extend(found)
        found_touching.extend(f for i, f in enumerate(found) if touching(i, true_corners))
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
    def mark(ok: bool) -> str:
        return "PASS" if ok else "FAIL"

    first = results[0]
    width = 14
    rows = [
        f"Whole-photo benchmark: {first.photos} realistic simulated photos with {first.cards} cards, seed {first.seed}",
        f"  {'detector':<26}" + "".join(f"{r.detector:>{width}}" for r in results),
        f"  {'cards found (>= 95%)':<26}" + "".join(f"{r.detection_recall:>{width}.1%}" for r in results),
        f"  {'  touching another card':<26}" + "".join(f"{r.recall_touching:>{width}.1%}" for r in results),
        f"  {'false detections':<26}" + "".join(f"{r.false_detections:>{width}}" for r in results),
        f"  {'found and identified':<26}" + "".join(f"{r.end_to_end_top1:>{width}.1%}" for r in results),
        f"  {'time per photo (<= 5 s)':<26}" + "".join(f"{r.seconds_per_photo:>{width - 2}.2f} s" for r in results),
        f"  {'result':<26}" + "".join(f"{mark(r.passed()):>{width}}" for r in results),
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
