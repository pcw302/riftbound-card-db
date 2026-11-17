"""Measure accuracy on REAL photos (`uv run riftbound-card-db evaluate-real`).

The simulated benchmark (evaluate.py) can only test what the simulator imitates.
This one uses real photos with the correct answers written down by hand:

  data/real_photos/            (gitignored: photos found online are not ours to publish)
    IMG_9360.jpeg
    ...
    labels.json   {"IMG_9360.jpeg": {"cards": ["Treasure Hunter", ...],
                                     "unlabelled_cards": 0, "source": "..."}}

"cards" lists the card names in the photo, without printing suffixes like
"(Metal)": a printing often can't be told from a photo, so the name is what is
scored. "unlabelled_cards" counts cards in the photo whose name isn't known;
they count for "cards found" but not for "names right".

Scoring ignores order: for each name, the photo gets as many points as the
smaller of "times labelled" and "times predicted".
"""

import json
import os
import time
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path

from riftbound_card_db.collection.scan import load_photo, scan_photo
from riftbound_card_db.errors import PipelineError
from riftbound_card_db.files import JsonObject, sha256_of
from riftbound_card_db.vision.detect import CardDetector
from riftbound_card_db.vision.embed import ImageEmbedder
from riftbound_card_db.vision.evaluate import base_name
from riftbound_card_db.vision.index import Index
from riftbound_card_db.vision.read_text import CardReader

LABELS_FIX = (
    "Put photos in data/real_photos/ and list their cards in data/real_photos/labels.json "
    '(see the docstring of vision/evaluate_real.py for the format).'
)


@dataclass
class PhotoResult:
    photo: str
    expected_cards: int  # labelled + unlabelled
    found_cards: int  # how many cards the detector found
    labelled: int
    names_right: int
    wrong: list[str]  # labelled names that were not predicted
    seconds: float


def read_labels(photo_dir: Path) -> dict[str, JsonObject]:
    labels_file = photo_dir / "labels.json"
    if not labels_file.is_file():
        raise PipelineError(f"No {labels_file}.", LABELS_FIX)
    try:
        labels: dict[str, JsonObject] = json.loads(labels_file.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise PipelineError(f"{labels_file} is not valid JSON: {e}", LABELS_FIX) from e
    for photo, info in labels.items():
        if not (photo_dir / photo).is_file():
            raise PipelineError(f"{labels_file} lists {photo}, but that photo isn't in {photo_dir}.", LABELS_FIX)
        if not isinstance(info, dict) or not isinstance(info.get("cards"), list):
            raise PipelineError(f"{labels_file}: {photo} needs a \"cards\" list.", LABELS_FIX)
    return labels


def score_names(labelled: list[str], predicted: list[str]) -> tuple[int, list[str]]:
    """How many labelled names were predicted (order ignored), and which ones were missed."""
    predicted_counts = Counter(predicted)
    right = 0
    missed = []
    for name, times in Counter(labelled).items():
        hits = min(times, predicted_counts[name])
        right += hits
        missed.extend([name] * (times - hits))
    return right, missed


def run_real_benchmark(
    photo_dir: Path,
    index: Index,
    embedder: ImageEmbedder,
    catalog_db: Path,
    detector: CardDetector,
    reader: CardReader | None = None,
) -> list[PhotoResult]:
    results = []
    for photo_name, info in read_labels(photo_dir).items():
        photo, _ = load_photo(photo_dir / photo_name)
        start = time.perf_counter()
        try:
            cards = scan_photo(photo, index, embedder, catalog_db, detector, reader)
        except PipelineError:
            cards = []  # no cards found: everything counts as missed
        seconds = time.perf_counter() - start

        predicted = []
        for card in cards:
            if card.candidates:
                predicted.append(base_name(card.candidates[0].card.name))
        labelled = [str(name) for name in info["cards"]]
        right, missed = score_names(labelled, predicted)
        results.append(
            PhotoResult(
                photo=photo_name,
                expected_cards=len(labelled) + int(info.get("unlabelled_cards", 0)),
                found_cards=len(cards),
                labelled=len(labelled),
                names_right=right,
                wrong=missed,
                seconds=seconds,
            )
        )
    return results


def format_real_report(results: list[PhotoResult]) -> str:
    lines = ["Real-photo benchmark (data/real_photos/)"]
    for r in results:
        lines.append(
            f"  {r.photo:30} cards found {r.found_cards:>2}/{r.expected_cards:<2}  "
            f"names right {r.names_right:>2}/{r.labelled:<2}  ({r.seconds:.1f} s)"
        )
        if r.wrong:
            lines.append(f"      missed: {', '.join(r.wrong)}")
    found = sum(r.found_cards for r in results)
    expected = sum(r.expected_cards for r in results)
    right = sum(r.names_right for r in results)
    labelled = sum(r.labelled for r in results)
    if labelled:
        lines.append(f"  TOTAL  cards found {found}/{expected}   names right {right}/{labelled} = {right / labelled:.0%}")
    return "\n".join(lines)


def models_used(head_path: Path, detector_weights: Path | None) -> dict[str, str]:
    """The `models` record of a run (see save_real_results): which files were scored, with
    their sha256, so the admin page's install gate can check they are still the same files.
    head_path may be missing (plain CLIP: "none"); detector_weights None means the classic
    detector ("classic")."""
    models = {"head": "none", "detector": "classic"}
    if head_path.is_file():
        models["head"] = str(head_path.resolve())
        models["head_sha256"] = sha256_of(head_path)
    if detector_weights is not None:
        models["detector"] = str(detector_weights.resolve())
        models["detector_sha256"] = sha256_of(detector_weights)
    return models


def save_real_results(results: list[PhotoResult], scans: JsonObject | None, models: dict[str, str], out: Path) -> Path:
    """Write one run to `out` as JSON and return `out`; the admin page reads it.

    {"models": {...}, "photos": [PhotoResult fields...], "scans": {...} or null}

    `models` says which files were scored, so a later step can check that a candidate
    file is still the one that was measured. Keys: "head" (the identification layer's
    resolved path, or "none" for plain CLIP) and "head_sha256" (absent for "none");
    "detector" (the detector weights' resolved path, or "classic") and "detector_sha256"
    (absent for "classic"). `scans` is the held-out-scans score (cards, right, skipped),
    or None when it was not measured.

    Written to a .tmp file first and then renamed, so a crash never leaves half a file."""
    out.parent.mkdir(parents=True, exist_ok=True)
    data = {"models": models, "photos": [asdict(r) for r in results], "scans": scans}
    tmp = out.with_name(out.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    os.replace(tmp, out)
    return out
