"""Train the AI card detector (`uv run riftbound-card-db train-detector`).

Why a trained detector: the classic OpenCV detector (detect.py) finds cards by
their outline, so two touching cards merge into one shape and clutter at the
photo's edge confuses it (seen on the first real photo, 2026-10). A trained
model learns what a card looks like, so it can tell touching cards apart.

The model is YOLO11n-OBB ("oriented bounding box"): a small neural network
that outputs a tilted rectangle around every object it recognises. We start
from weights pretrained on aerial photos (where it finds tilted ships, planes
etc.) and fine-tune it on simulated photos of cards (synthetic.py), so it
needs no hand-labelled photos.

Steps: write_dataset() renders seeded scenes and their corner labels in YOLO's
format; train() fine-tunes and copies the best weights to models/card_detector.pt,
which is committed so nobody else has to train.
"""

import shutil
from pathlib import Path

import numpy as np
from PIL import Image

from riftbound_card_db.errors import PipelineError
from riftbound_card_db.paths import MODELS_DIR
from riftbound_card_db.vision.synthetic import simulate_realistic_scene
from riftbound_card_db.vision.telemetry import disable_ultralytics_telemetry

DETECTOR_PATH = MODELS_DIR / "card_detector.pt"  # the trained model, committed to the repo
BASE_MODEL = MODELS_DIR / "yolo11n-obb.pt"  # pretrained starting point, downloaded once (not committed)
IMAGE_SIZE = 640  # YOLO shrinks every photo to this size; cards are still ~100 px tall
SAVED_PHOTO_SIZE = 1024  # dataset images are stored this big (enough for IMAGE_SIZE, saves disk)


def label_line(corners: np.ndarray, width: int, height: int) -> str:
    """One card in YOLO-OBB format: class 0, then the 4 corners as fractions of the photo size."""
    points = " ".join(f"{x / width:.6f} {y / height:.6f}" for x, y in corners)
    return f"0 {points}"


def write_photo(card_files: list[Path], rng: np.random.Generator, image_path: Path, label_path: Path) -> None:
    """Render one simulated photo with 2-8 cards; save it shrunk, plus its YOLO label file."""
    cards_in_photo = min(int(rng.integers(2, 9)), len(card_files))  # 2-8, fewer if there are fewer images
    chosen = rng.choice(len(card_files), size=cards_in_photo, replace=False)
    cards: list[Image.Image] = [Image.open(card_files[int(j)]) for j in chosen]
    scene, true_corners, _ = simulate_realistic_scene(cards, rng)
    scale = SAVED_PHOTO_SIZE / max(scene.size)  # the longest side becomes SAVED_PHOTO_SIZE
    small = scene.resize((round(scene.width * scale), round(scene.height * scale)))
    small.save(image_path, quality=90)
    # The corners must shrink with the photo; label_line then turns them into fractions.
    lines = [label_line(corners * scale, small.width, small.height) for corners in true_corners]
    label_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_dataset(image_dir: Path, out_dir: Path, train_photos: int, val_photos: int, seed: int) -> Path:
    """Render simulated photos plus labels; return the data.yaml file YOLO trains from."""
    rng = np.random.default_rng(seed)
    card_files = sorted(image_dir.glob("*.jpg"))
    if not card_files:
        raise PipelineError(f"No card images in {image_dir}.", "Run `uv run riftbound-card-db update` first.")
    # All training photos first, then the validation photos, all from the one generator.
    for split, photo_count in (("train", train_photos), ("val", val_photos)):
        images_dir = out_dir / "images" / split
        labels_dir = out_dir / "labels" / split
        images_dir.mkdir(parents=True, exist_ok=True)
        labels_dir.mkdir(parents=True, exist_ok=True)
        for photo_number in range(photo_count):
            file_stem = f"{photo_number:05d}"  # 00000, 00001, ...
            write_photo(card_files, rng, images_dir / f"{file_stem}.jpg", labels_dir / f"{file_stem}.txt")

    yaml_lines = [
        f"path: {out_dir.resolve()}",
        "train: images/train",
        "val: images/val",
        "names:",
        "  0: card",  # class number 0 is called "card"
    ]
    data_yaml = out_dir / "data.yaml"
    data_yaml.write_text("\n".join(yaml_lines) + "\n", encoding="utf-8")
    return data_yaml


def train(data_yaml: Path, run_dir: Path, epochs: int, seed: int) -> Path:
    """Fine-tune the pretrained model on the dataset. Returns the path of the best new weights.

    The committed model (DETECTOR_PATH) is NOT replaced here: a quick test run
    must never overwrite the real detector. install_detector() does that, only
    when asked (`train-detector --install`).
    """
    from ultralytics import YOLO  # imported here: it's slow to import and only needed for training

    disable_ultralytics_telemetry()
    BASE_MODEL.parent.mkdir(parents=True, exist_ok=True)
    model = YOLO(str(BASE_MODEL))  # downloads the pretrained weights on first use
    model.train(
        data=str(data_yaml),
        epochs=epochs,
        imgsz=IMAGE_SIZE,
        batch=16,  # photos per training step
        device="cpu",
        workers=6,  # parallel processes preparing photos; without them the model waits on data
        seed=seed,
        deterministic=True,  # same data + seed gives the same model (as far as the CPU allows)
        project=str(run_dir.resolve()),
        name="card_detector",
        exist_ok=True,  # training again overwrites the same run folder
        plots=False,  # don't save training charts
        verbose=False,
    )
    return run_dir / "card_detector" / "weights" / "best.pt"


def install_detector(new_weights: Path) -> Path:
    """Make new_weights the detector the app uses (replacing models/card_detector.pt)."""
    DETECTOR_PATH.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(new_weights, DETECTOR_PATH)
    return DETECTOR_PATH
