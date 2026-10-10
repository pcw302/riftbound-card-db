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

from riftbound_card_db.vision.synthetic import simulate_realistic_scene

DETECTOR_PATH = Path("models/card_detector.pt")  # the trained model, committed to the repo
BASE_MODEL = Path("models/yolo11n-obb.pt")  # pretrained starting point, downloaded once (not committed)
IMAGE_SIZE = 640  # YOLO shrinks every photo to this size; cards are still ~100 px tall
SAVED_PHOTO_SIZE = 1024  # dataset images are stored this big (enough for IMAGE_SIZE, saves disk)


def disable_ultralytics_telemetry() -> None:
    """Ultralytics sends anonymous usage statistics by default; this project doesn't."""
    from ultralytics import settings

    settings.update({"sync": False})


def label_line(corners: np.ndarray, width: int, height: int) -> str:
    """One card in YOLO-OBB format: class 0, then the 4 corners as fractions of the photo size."""
    points = " ".join(f"{x / width:.6f} {y / height:.6f}" for x, y in corners)
    return f"0 {points}"


def write_dataset(image_dir: Path, out_dir: Path, train_photos: int, val_photos: int, seed: int) -> Path:
    """Render simulated photos plus labels; return the data.yaml file YOLO trains from."""
    rng = np.random.default_rng(seed)
    card_files = sorted(image_dir.glob("*.jpg"))
    if not card_files:
        from riftbound_card_db.errors import PipelineError

        raise PipelineError(f"No card images in {image_dir}.", "Run `uv run riftbound-card-db update` first.")
    for split, count in (("train", train_photos), ("val", val_photos)):
        (out_dir / "images" / split).mkdir(parents=True, exist_ok=True)
        (out_dir / "labels" / split).mkdir(parents=True, exist_ok=True)
        for i in range(count):
            count = min(int(rng.integers(2, 9)), len(card_files))  # 2-8 cards per photo
            chosen = rng.choice(len(card_files), size=count, replace=False)
            cards: list[Image.Image] = [Image.open(card_files[int(j)]) for j in chosen]
            scene, truth, _ = simulate_realistic_scene(cards, rng)
            scale = SAVED_PHOTO_SIZE / max(scene.size)
            small = scene.resize((round(scene.width * scale), round(scene.height * scale)))
            small.save(out_dir / "images" / split / f"{i:05d}.jpg", quality=90)
            lines = [label_line(c * scale, small.width, small.height) for c in truth]
            (out_dir / "labels" / split / f"{i:05d}.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    data_yaml = out_dir / "data.yaml"
    data_yaml.write_text(
        f"path: {out_dir.resolve()}\ntrain: images/train\nval: images/val\nnames:\n  0: card\n", encoding="utf-8"
    )
    return data_yaml


def train(data_yaml: Path, run_dir: Path, epochs: int, seed: int) -> Path:
    """Fine-tune the pretrained model on the dataset; copy the best weights to DETECTOR_PATH."""
    from ultralytics import YOLO  # imported here: it's slow to import and only needed for training

    disable_ultralytics_telemetry()
    BASE_MODEL.parent.mkdir(parents=True, exist_ok=True)
    model = YOLO(str(BASE_MODEL))  # downloads the pretrained weights on first use
    model.train(
        data=str(data_yaml),
        epochs=epochs,
        imgsz=IMAGE_SIZE,
        batch=16,
        device="cpu",
        workers=6,  # parallel processes preparing photos; without them the model waits on data
        seed=seed,
        deterministic=True,  # same data + seed gives the same model (as far as the CPU allows)
        project=str(run_dir.resolve()),
        name="card_detector",
        exist_ok=True,
        plots=False,
        verbose=False,
    )
    best = run_dir / "card_detector" / "weights" / "best.pt"
    DETECTOR_PATH.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(best, DETECTOR_PATH)
    return DETECTOR_PATH
