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
from riftbound_card_db.vision.telemetry import disable_ultralytics_telemetry, stop_ultralytics_installs
from riftbound_card_db.vision.train_detector import DETECTOR_PATH, IMAGE_SIZE

MIN_CONFIDENCE = 0.5  # the model's own certainty (0-1) needed to count something as a card


class AIDetector:
    """The trained YOLO-OBB model (models/card_detector.pt). The default detector."""

    name = "ai"

    def __init__(self, weights: Path = DETECTOR_PATH) -> None:
        if not weights.is_file():
            raise PipelineError(
                f"The trained card detector {weights} is missing.",
                "Get it with `git pull`, train it with `uv run riftbound-card-db train-detector`, "
                "or use `--detector classic`.",
            )
        disable_ultralytics_telemetry()  # before the model is used, so no usage events are sent
        stop_ultralytics_installs()
        self.model = YOLO(str(weights), task="obb")

    def detect(self, photo: Image.Image) -> list[Detection]:
        rgb_photo = photo.convert("RGB")
        rgb = np.asarray(rgb_photo)
        # Ultralytics expects OpenCV's BGR colour order for arrays, so pass the PIL image instead.
        results = list(
            self.model.predict(rgb_photo, imgsz=IMAGE_SIZE, conf=MIN_CONFIDENCE, device="cpu", verbose=False)
        )
        result = results[0]  # one photo in, one result out
        if not isinstance(result, Results) or result.obb is None or len(result.obb) == 0:
            return []  # no cards found
        corners = result.obb.xyxyxyxy  # (n, 4, 2): the 4 corners of each tilted box, in photo pixels
        if isinstance(corners, torch.Tensor):
            boxes = corners.cpu().numpy()  # PyTorch tensor -> NumPy array
        else:
            boxes = np.asarray(corners)
        found = [order_corners(box.astype(np.float32)) for box in boxes]
        detections = []
        for box_corners in reading_order(found, rgb.shape[0]):
            detections.append(Detection(crop=flatten(rgb, box_corners), corners=box_corners))
        return detections
