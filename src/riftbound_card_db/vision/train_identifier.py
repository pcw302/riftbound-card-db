"""Train a small identification layer on top of CLIP (`uv run riftbound-card-db train-identifier`).

CLIP was trained on general internet images, not Riftbound cards. On blurry or
foil cards its 512 numbers drift towards a few "average-looking" cards (seen on
the first image found online). This trains one extra layer, a 512 x 512 matrix
W, that re-maps CLIP's numbers so that a photo of a card lands next to that
card's official picture.

  - CLIP itself is not changed ("frozen"); only W is learned.
  - W starts as the identity matrix ("change nothing"), so training can only
    move away from plain CLIP when that helps.
  - Training data needs no labelling: simulated photos (synthetic.py, including
    foil and tiny cards) of every official picture, each paired with the
    picture it came from.
  - The loss asks, for each photo, "which of ALL the official pictures is
    yours?" (cross-entropy over cosine similarities), which is exactly the
    question identify() answers.
  - 15% of the cards are kept out of training completely. Their score shows
    whether W also helps on cards it never saw, as happens with a new set.

Using W is cheap: both the official pictures' vectors and each photo's vector
are multiplied by W (see Index.project). W is saved as a NumPy file, so no
PyTorch is needed to use it.
"""

import json
import shutil
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np
from PIL import Image

from riftbound_card_db.admin.scan_data import ScanCrop
from riftbound_card_db.vision.embed import ImageEmbedder
from riftbound_card_db.vision.index import HEAD_PATH, Index, project
from riftbound_card_db.vision.synthetic import simulate_photo, simulate_tough_photo

HELD_OUT_SHARE = 0.15  # share of cards never trained on, to measure new-set performance
TEMPERATURE = 0.05  # sharpens the softmax over similarities (a standard value for this loss)
STAY_CLOSE_TO_CLIP = 0.1  # penalty for moving W far from "change nothing"
# Real crops are few; each is repeated until they make about 10% of the training examples,
# so they matter without drowning the simulated cards.
SCAN_SHARE = 0.10


@dataclass
class PhotoVectors:
    vectors: np.ndarray  # (n, 512) CLIP vectors of simulated photos
    rows: np.ndarray  # (n,) which official picture (index row) each photo is of
    tough: np.ndarray  # (n,) True for foil/tiny photos


@dataclass
class TrainingReport:
    seed: int
    photos_per_card: int
    epochs: int
    held_out_cards: int
    trained_cards: int
    # top-1 accuracy (the right picture ranked first), before (plain CLIP) and after W
    trained_cards_before: float
    trained_cards_after: float
    held_out_before: float
    held_out_after: float
    held_out_tough_before: float
    held_out_tough_after: float
    scan_cards: int = 0  # repeated real training examples (not distinct cards); 0 without --with-scans


def card_picture(image_dir: Path, image_file: str) -> Image.Image:
    with Image.open(image_dir / image_file) as picture:
        return picture.convert("RGB")


def make_photo_vectors(
    index: Index, image_dir: Path, embedder: ImageEmbedder, rows: list[int], photos_per_card: int, seed: int
) -> PhotoVectors:
    """Simulate photos of the given index rows (half normal, half tough) and embed them with CLIP."""
    rng = np.random.default_rng(seed)
    vectors = []
    photo_rows = []
    tough = []
    batch: list[Image.Image] = []
    for count, row in enumerate(rows, 1):
        picture = card_picture(image_dir, index.entries[row].image)
        for photo_number in range(photos_per_card):
            is_tough = photo_number % 2 == 1  # every second photo is a tough one
            if is_tough:
                batch.append(simulate_tough_photo(picture, rng, turn_like_detector=False))
            else:
                batch.append(simulate_photo(picture, rng, turn_like_detector=False))
            photo_rows.append(row)
            tough.append(is_tough)
        if len(batch) >= 256 or count == len(rows):  # embed in chunks to keep memory low
            vectors.append(embedder.embed(batch))
            batch = []
        if count % 200 == 0:
            print(f"  embedded photos of {count}/{len(rows)} cards")
    return PhotoVectors(np.concatenate(vectors), np.array(photo_rows), np.array(tough))


def scan_photo_vectors(
    train: list[ScanCrop],
    index: Index,
    embedder: ImageEmbedder,
    simulated_count: int,
    target_share: float = SCAN_SHARE,
    excluded_rows: frozenset[int] = frozenset(),
) -> PhotoVectors:
    """CLIP vectors of confirmed real crops, each repeated so that together they make about
    `target_share` of all training examples (`simulated_count` simulated ones plus these).
    Crops of cards in `excluded_rows` (the held-out cards) are dropped, so the held-out score stays "never seen"."""
    row_of = {card_id: row for row, entry in enumerate(index.entries) for card_id in entry.card_ids}
    known = [c for c in train if c.card_id in row_of]
    if len(known) < len(train):
        print(f"skipped {len(train) - len(known)} scan card(s): not in the index")
    usable = [c for c in known if row_of[c.card_id] not in excluded_rows]
    if len(usable) < len(known):
        print(f"skipped {len(known) - len(usable)} scan card(s): card is held out of training")
    if not usable:
        return PhotoVectors(np.empty((0, 512), dtype=np.float32), np.empty(0, dtype=int), np.empty(0, dtype=bool))
    # Embedded once, then repeated: the same crop twice gives the same vector.
    vectors = embedder.embed([c.crop for c in usable])
    # We want n / (simulated + n) = share, so n = share * simulated / (1 - share) real examples in all.
    repeats = max(1, round(target_share * simulated_count / (1 - target_share) / len(usable)))
    rows = np.array([row_of[c.card_id] for c in usable])
    return PhotoVectors(
        np.repeat(vectors, repeats, axis=0), np.repeat(rows, repeats), np.zeros(len(usable) * repeats, dtype=bool)
    )


def top1_accuracy(photo_vectors: np.ndarray, rows: np.ndarray, official: np.ndarray, head: np.ndarray | None) -> float:
    """Share of photos whose own official picture is the most similar one."""
    if len(rows) == 0:
        return 0.0
    if head is not None:
        photo_vectors = project(photo_vectors, head)
        official = project(official, head)
    best_rows = np.argmax(photo_vectors @ official.T, axis=1)
    return float(np.mean(best_rows == rows))


def train_head(train: PhotoVectors, official: np.ndarray, epochs: int, seed: int) -> np.ndarray:
    """Learn W with PyTorch. Returns it as a (512, 512) NumPy array."""
    import torch  # only needed for training

    torch.manual_seed(seed)
    size = official.shape[1]
    head = torch.nn.Parameter(torch.eye(size))  # start as "change nothing"
    optimiser = torch.optim.Adam([head], lr=1e-3)
    photos = torch.from_numpy(train.vectors)
    targets = torch.from_numpy(train.rows).long()
    official_t = torch.from_numpy(official)
    identity = torch.eye(size)
    batch_size = 256

    for epoch in range(1, epochs + 1):
        order = torch.randperm(len(photos))
        total_loss = 0.0
        for start in range(0, len(photos), batch_size):
            batch = order[start:start + batch_size]
            photo_out = torch.nn.functional.normalize(photos[batch] @ head.T, dim=1)
            official_out = torch.nn.functional.normalize(official_t @ head.T, dim=1)
            # Similarity of each photo to every official picture; the right one should win.
            logits = photo_out @ official_out.T / TEMPERATURE
            loss = torch.nn.functional.cross_entropy(logits, targets[batch])
            loss = loss + STAY_CLOSE_TO_CLIP * ((head - identity) ** 2).sum()
            optimiser.zero_grad()
            loss.backward()
            optimiser.step()
            total_loss += float(loss.detach()) * len(batch)  # detach: just the number, for printing
        if epoch == 1 or epoch % 5 == 0 or epoch == epochs:
            print(f"  epoch {epoch}/{epochs}: loss {total_loss / len(photos):.3f}")
    return head.detach().numpy().astype(np.float32)


def train_identifier(
    index: Index, image_dir: Path, embedder: ImageEmbedder, run_dir: Path, photos_per_card: int, epochs: int, seed: int,
    scan_crops: list[ScanCrop] | None = None,
) -> tuple[Path, TrainingReport]:
    """Make the data, train W, and measure it. Returns the saved W's path and the report."""
    official = index.plain_clip_embeddings()  # train on plain CLIP vectors, even if a layer is in use
    rng = np.random.default_rng(seed)
    all_rows = rng.permutation(len(index.entries))
    held_out_count = int(len(all_rows) * HELD_OUT_SHARE)
    held_out_rows = sorted(int(row) for row in all_rows[:held_out_count])
    trained_rows = sorted(int(row) for row in all_rows[held_out_count:])

    print(f"Simulating {photos_per_card} training photos for each of {len(trained_rows)} cards...")
    train = make_photo_vectors(index, image_dir, embedder, trained_rows, photos_per_card, seed)
    scan_cards = 0
    if scan_crops:
        real = scan_photo_vectors(scan_crops, index, embedder, len(train.rows), excluded_rows=frozenset(held_out_rows))
        scan_cards = len(real.rows)
        train = PhotoVectors(
            np.concatenate([train.vectors, real.vectors]), np.concatenate([train.rows, real.rows]),
            np.concatenate([train.tough, real.tough]),
        )
    print(f"Simulating 2 test photos for each of {len(held_out_rows)} held-out cards and 300 trained cards...")
    held_out = make_photo_vectors(index, image_dir, embedder, held_out_rows, 2, seed + 1)
    trained_test = make_photo_vectors(index, image_dir, embedder, trained_rows[:300], 2, seed + 2)

    print(f"Training the identification layer for {epochs} epochs...")
    head = train_head(train, official, epochs, seed)

    tough = held_out.tough
    report = TrainingReport(
        seed=seed,
        photos_per_card=photos_per_card,
        epochs=epochs,
        held_out_cards=len(held_out_rows),
        trained_cards=len(trained_rows),
        trained_cards_before=top1_accuracy(trained_test.vectors, trained_test.rows, official, None),
        trained_cards_after=top1_accuracy(trained_test.vectors, trained_test.rows, official, head),
        held_out_before=top1_accuracy(held_out.vectors, held_out.rows, official, None),
        held_out_after=top1_accuracy(held_out.vectors, held_out.rows, official, head),
        held_out_tough_before=top1_accuracy(held_out.vectors[tough], held_out.rows[tough], official, None),
        held_out_tough_after=top1_accuracy(held_out.vectors[tough], held_out.rows[tough], official, head),
        scan_cards=scan_cards,
    )
    run_dir.mkdir(parents=True, exist_ok=True)
    head_path = run_dir / "identify_head.npy"
    np.save(head_path, head)
    (run_dir / "report.json").write_text(json.dumps(asdict(report), indent=1), encoding="utf-8")
    return head_path, report


def format_training_report(report: TrainingReport) -> str:
    lines = [
        "Identification layer: right picture ranked first (simulated photos)",
        f"                                   plain CLIP   with layer",
        f"  cards it trained on              {report.trained_cards_before:9.1%}   {report.trained_cards_after:9.1%}",
        f"  held-out cards (never seen)      {report.held_out_before:9.1%}   {report.held_out_after:9.1%}",
        f"    of which foil/tiny photos      {report.held_out_tough_before:9.1%}   {report.held_out_tough_after:9.1%}",
    ]
    if report.scan_cards:
        lines.append(f"Also trained on {report.scan_cards} real scan examples (confirmed crops, repeated).")
    return "\n".join(lines)


def install_head(new_head: Path) -> Path:
    """Make new_head the identification layer in use (replacing models/identify_head.npy)."""
    HEAD_PATH.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(new_head, HEAD_PATH)
    return HEAD_PATH
