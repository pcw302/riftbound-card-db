"""Find cards with the trained AI detector (see train_detector.py for how it was made).

The model looks at the whole photo (shrunk to 640 px) and outputs a tilted
rectangle plus a confidence for every card it sees. Because it has learned what
a card looks like rather than just following outlines, touching cards and
clutter at the photo's edge don't confuse it the way they confuse the classic
detector. Each rectangle is then flattened into an upright card image exactly
like the classic detector does, so identification works the same way.
"""

from pathlib import Path

import numpy as np
import torch
from PIL import Image
from ultralytics import YOLO
from ultralytics.engine.results import Results

from riftbound_card_db.errors import PipelineError
from riftbound_card_db.vision.detect import Detection, flatten, order_corners, reading_order
from riftbound_card_db.vision.train_detector import DETECTOR_PATH, IMAGE_SIZE

MIN_CONFIDENCE = 0.5  # the model's own certainty (0-1) needed to count something as a card


class AIDetector:
    name = "ai"

    def __init__(self, weights: Path = DETECTOR_PATH) -> None:
        if not weights.is_file():
            raise PipelineError(
                f"The trained card detector {weights} is missing.",
                "Get it with `git pull`, train it with `uv run riftbound-card-db train-detector`, "
                "or use `--detector classic`.",
            )
        self.model = YOLO(str(weights), task="obb")

    def detect(self, photo: Image.Image) -> list[Detection]:
        rgb = np.asarray(photo.convert("RGB"))
        # Ultralytics expects OpenCV's BGR colour order for arrays, so pass the PIL image instead.
        results = list(
            self.model.predict(photo.convert("RGB"), imgsz=IMAGE_SIZE, conf=MIN_CONFIDENCE, device="cpu", verbose=False)
        )
        result = results[0]  # one photo in, one result out
        if not isinstance(result, Results) or result.obb is None or len(result.obb) == 0:
            return []
        corners = result.obb.xyxyxyxy  # (n, 4, 2) corners in original photo pixels
        boxes = corners.cpu().numpy() if isinstance(corners, torch.Tensor) else np.asarray(corners)
        found = [order_corners(box.astype(np.float32)) for box in boxes]
        return [Detection(crop=flatten(rgb, c), corners=c) for c in reading_order(found, rgb.shape[0])]
