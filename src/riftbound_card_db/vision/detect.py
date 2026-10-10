"""Find every card in a photo and cut each one out as an upright, flat image.

Classic computer vision (OpenCV), no AI model: a card is a large, roughly
rectangular shape with a card's proportions. Steps:

1. Shrink the photo (phones take 12+ megapixel photos; detection doesn't need it).
2. Mark where cards could be, in two independent ways, because each one fails
   in different photos:
   a. edges (Canny): outlines wherever brightness changes sharply. Fails when
      part of a card's edge blends into the table, leaving only the inner art.
   b. table difference: estimate the table colour from the photo's border and
      mark everything that looks different. Fails on dark tables, where the
      cards' black borders look like the table, which is where (a) still works.
3. Take the outer outline of every marked shape (contours) and keep those that
   are big enough, four-cornered, roughly rectangular (every corner 90 +/- 25
   degrees) and shaped like a card (63 x 88 mm, ratio 0.72). The corner check
   matters: without it, glare spots merged with cards passed as huge "cards".
   If one candidate sits inside a bigger one, only the bigger one is kept.

Known weakness (from the benchmark): borderless full-art cards with soft edges
on a similar-coloured table are sometimes missed. The app shows what was found,
so the user can retake the photo.
4. "Un-tilt" each card with a perspective warp, into a 372 x 520 portrait image.

identify() then works out which card each crop is, including which way up.
"""

from dataclasses import dataclass
from typing import Protocol

import cv2
import numpy as np
from PIL import Image

OUTPUT_SIZE = (372, 520)  # width, height of each flattened card crop (portrait)
WORK_SIZE = 1600  # longest side of the photo while detecting, in pixels
MIN_AREA = 0.01  # a card must cover at least 1% of the photo...
MAX_AREA = 0.9  # ...and at most 90% (bigger is probably the table edge)
CARD_RATIO = 63 / 88  # short side / long side of a Riftbound card
RATIO_TOLERANCE = 0.18  # perspective makes cards look a bit squashed
MAX_CORNER_SKEW = 25  # each corner must be 90 +/- 25 degrees; rules out stretched glare shapes


@dataclass
class Detection:
    crop: Image.Image  # the card, flattened and stood upright (portrait)
    corners: np.ndarray  # (4, 2) corner positions in the original photo, clockwise from top-left


class CardDetector(Protocol):
    """Anything that finds cards in a photo. Two exist: ClassicDetector (below) and
    AIDetector (ai_detect.py). Scanning and the benchmark accept either."""

    name: str

    def detect(self, photo: Image.Image) -> list[Detection]: ...


def order_corners(points: np.ndarray) -> np.ndarray:
    """Sort 4 points clockwise starting top-left (the order the perspective warp expects)."""
    centre = points.mean(axis=0)
    angles = np.arctan2(points[:, 1] - centre[1], points[:, 0] - centre[0])
    ordered = points[np.argsort(angles)]  # clockwise on screen, because y points down
    start = int(np.argmin(ordered.sum(axis=1)))  # top-left has the smallest x + y
    return np.roll(ordered, -start, axis=0)


def four_corners(contour: np.ndarray) -> np.ndarray | None:
    """Simplify an outline to 4 corners, or None if it isn't four-sided.

    Cards have rounded corners, so the outline is first wrapped in its convex
    hull and then simplified with a growing tolerance until 4 points remain.
    """
    hull = cv2.convexHull(contour)
    perimeter = cv2.arcLength(hull, closed=True)
    for tolerance in (0.02, 0.03, 0.04, 0.05):
        approx = cv2.approxPolyDP(hull, tolerance * perimeter, closed=True)
        if len(approx) == 4:
            return approx.reshape(4, 2).astype(np.float32)
    return None


def side_lengths(corners: np.ndarray) -> tuple[float, float]:
    """Average lengths of the two pairs of opposite sides: (short, long)."""
    top, right, bottom, left = (float(np.linalg.norm(corners[i] - corners[(i + 1) % 4])) for i in range(4))
    a, b = (top + bottom) / 2, (left + right) / 2
    return min(a, b), max(a, b)


def corner_angles(corners: np.ndarray) -> list[float]:
    """Interior angle at each corner, in degrees."""
    angles = []
    for i in range(4):
        a = corners[i - 1] - corners[i]
        b = corners[(i + 1) % 4] - corners[i]
        cosine = float(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b)))
        angles.append(float(np.degrees(np.arccos(np.clip(cosine, -1, 1)))))
    return angles


def looks_like_card(corners: np.ndarray, photo_area: float) -> bool:
    """Big enough, convex, roughly rectangular, and with a card's proportions."""
    area = float(cv2.contourArea(corners))
    if not MIN_AREA * photo_area <= area <= MAX_AREA * photo_area:
        return False
    if not cv2.isContourConvex(corners.reshape(-1, 1, 2)):
        return False
    if any(abs(angle - 90) > MAX_CORNER_SKEW for angle in corner_angles(corners)):
        return False
    short, long = side_lengths(corners)
    return abs(short / long - CARD_RATIO) <= RATIO_TOLERANCE


def edge_map(gray: np.ndarray) -> np.ndarray:
    blurred = cv2.GaussianBlur(gray, (5, 5), 0)
    median = float(np.median(blurred))
    # Thresholds relative to the photo's typical brightness, so dim photos still give edges.
    edges = cv2.Canny(blurred, int(max(0, 0.66 * median)), int(min(255, 1.33 * median)))
    return cv2.dilate(edges, np.ones((5, 5), np.uint8), iterations=2)


def table_difference_map(rgb: np.ndarray) -> np.ndarray:
    """Pixels whose colour differs clearly from the table (assumes the photo's border is table)."""
    lab = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB).astype(np.float32)  # Lab: distances match perceived colour
    band = 10
    border = np.concatenate([
        lab[:band].reshape(-1, 3), lab[-band:].reshape(-1, 3), lab[:, :band].reshape(-1, 3), lab[:, -band:].reshape(-1, 3)
    ])
    table_colour = np.median(border, axis=0)
    distance = np.linalg.norm(lab - table_colour, axis=2)
    distance = np.clip(distance * 255 / max(float(distance.max()), 1.0), 0, 255).astype(np.uint8)
    # Otsu picks the cut-off between "table" and "not table" from the photo itself.
    _, mask = cv2.threshold(distance, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    kernel = np.ones((7, 7), np.uint8)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel)  # remove specks of texture and noise
    return cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel, iterations=2)  # fill small holes


def card_candidates(binary: np.ndarray, photo_area: float) -> list[np.ndarray]:
    contours, _ = cv2.findContours(binary, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    found = []
    for contour in contours:
        corners = four_corners(contour)
        if corners is not None and looks_like_card(corners, photo_area):
            found.append(order_corners(corners))
    return found


def keep_outermost(candidates: list[np.ndarray]) -> list[np.ndarray]:
    """Drop any candidate whose centre lies inside a bigger one (a card's inner art, or a duplicate)."""
    kept: list[np.ndarray] = []
    for corners in sorted(candidates, key=lambda c: -float(cv2.contourArea(c))):
        centre = tuple(float(v) for v in corners.mean(axis=0))
        if all(cv2.pointPolygonTest(k.reshape(-1, 1, 2), centre, measureDist=False) < 0 for k in kept):
            kept.append(corners)
    return kept


def flatten(photo: np.ndarray, corners: np.ndarray) -> Image.Image:
    """Perspective-warp the card at `corners` into an upright OUTPUT_SIZE image."""
    out_w, out_h = OUTPUT_SIZE
    top_side = float(np.linalg.norm(corners[1] - corners[0]))
    left_side = float(np.linalg.norm(corners[3] - corners[0]))
    if top_side > left_side:  # card lies sideways: start from the next corner so its long side ends up vertical
        corners = np.roll(corners, -1, axis=0)
    target = np.array([[0, 0], [out_w, 0], [out_w, out_h], [0, out_h]], dtype=np.float32)
    matrix = cv2.getPerspectiveTransform(corners.astype(np.float32), target)
    return Image.fromarray(cv2.warpPerspective(photo, matrix, (out_w, out_h)))


def detect_cards(photo: Image.Image) -> list[Detection]:
    """Every card found in the photo, top-to-bottom then left-to-right."""
    rgb = np.asarray(photo.convert("RGB"))
    scale = min(1.0, WORK_SIZE / max(rgb.shape[:2]))
    small = cv2.resize(rgb, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1 else rgb
    gray = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY)
    photo_area = float(gray.shape[0] * gray.shape[1])

    candidates = card_candidates(edge_map(gray), photo_area) + card_candidates(table_difference_map(small), photo_area)
    found = [corners / scale for corners in keep_outermost(candidates)]  # back to full-resolution coordinates

    return [Detection(crop=flatten(rgb, c), corners=c) for c in reading_order(found, rgb.shape[0])]


def reading_order(found: list[np.ndarray], photo_height: int) -> list[np.ndarray]:
    """Sort cards top-to-bottom (in 4 bands), then left-to-right, like the user laid them out."""
    return sorted(found, key=lambda c: (round(float(c[:, 1].mean()) / (photo_height / 4)), float(c[:, 0].mean())))


class ClassicDetector:
    """The OpenCV outline detector above. Kept for comparison and as a fallback without the AI model."""

    name = "classic"

    def detect(self, photo: Image.Image) -> list[Detection]:
        return detect_cards(photo)
