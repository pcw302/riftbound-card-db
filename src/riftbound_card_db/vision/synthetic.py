"""Make realistic "phone photo" versions of official card images, for benchmarking.

We have no labelled photos of real cards yet, so the benchmark creates them:
each official image is distorted the way a phone photo would be, and we check
whether identify() still finds the right card. Every random choice comes from
one seeded generator, so the same seed always produces exactly the same images
and the benchmark result is reproducible.

What each distortion imitates:
  perspective   the phone isn't held perfectly flat above the card, and the
                card detector's corners are a few pixels off (so a sliver of
                table shows or an edge of the card is cut)
  rotation      cards upside down, landscape cards turned on their side
  lighting      dim rooms, warm/cool light, a shadow across the card
  glare         reflections on glossy cards or sleeves
  blur, noise   slight focus or hand-shake blur, sensor noise
  resolution    the card only fills part of the photo, then JPEG compression
"""

import io

import cv2
import numpy as np
from PIL import Image

from riftbound_card_db.vision.detect import OUTPUT_SIZE


def perspective(card: np.ndarray, rng: np.random.Generator, corner_jitter: float) -> np.ndarray:
    """Warp the card as if seen at a slight angle, with imperfect detected corners."""
    h, w = card.shape[:2]
    out_w, out_h = OUTPUT_SIZE
    src = np.array([[0, 0], [w, 0], [w, h], [0, h]], dtype=np.float32)
    dst = np.array([[0, 0], [out_w, 0], [out_w, out_h], [0, out_h]], dtype=np.float32)
    dst += rng.uniform(-corner_jitter, corner_jitter, size=(4, 2)).astype(np.float32) * [out_w, out_h]
    matrix = cv2.getPerspectiveTransform(src, dst)
    table = tuple(int(c) for c in rng.integers(20, 90, size=3))  # dark-ish table colour around the card
    return cv2.warpPerspective(card, matrix, (out_w, out_h), borderMode=cv2.BORDER_CONSTANT, borderValue=table)


def lighting(img: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    """Overall brightness, contrast and colour cast, plus a soft shadow gradient."""
    out = img.astype(np.float32)
    out = (out - 128) * rng.uniform(0.8, 1.1) + 128  # contrast
    out *= rng.uniform(0.6, 1.25)  # brightness
    out *= rng.uniform(0.9, 1.1, size=3)  # warm/cool colour cast, per RGB channel
    h, w = out.shape[:2]
    angle = rng.uniform(0, 2 * np.pi)
    ys, xs = np.mgrid[0:h, 0:w]
    ramp = (xs / w - 0.5) * np.cos(angle) + (ys / h - 0.5) * np.sin(angle)  # -0.7..0.7 across the card
    out *= (1 - rng.uniform(0, 0.4) * (ramp + 0.7) / 1.4)[..., None]  # up to 40% darker on one side
    return np.clip(out, 0, 255).astype(np.uint8)


def glare(img: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    """A soft white reflection somewhere on the card."""
    h, w = img.shape[:2]
    cx, cy = rng.uniform(0, w), rng.uniform(0, h)
    rx, ry = rng.uniform(0.1, 0.35) * w, rng.uniform(0.05, 0.2) * h
    ys, xs = np.mgrid[0:h, 0:w]
    blob = np.exp(-(((xs - cx) / rx) ** 2 + ((ys - cy) / ry) ** 2))  # 1 at the centre, fading out
    alpha: np.ndarray = (blob * rng.uniform(0.3, 0.7))[..., None]
    blended: np.ndarray = img * (1 - alpha) + 255 * alpha  # mix the card towards white
    return blended.astype(np.uint8)


def blur_and_noise(img: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    sigma = rng.uniform(0, 1.5)
    if sigma > 0.3:
        img = cv2.GaussianBlur(img, (0, 0), sigma)
    noise = rng.normal(0, rng.uniform(0, 6), size=img.shape)
    return np.clip(img + noise, 0, 255).astype(np.uint8)


def low_resolution_jpeg(img: np.ndarray, rng: np.random.Generator) -> Image.Image:
    scale = rng.uniform(0.5, 1.0)
    h, w = img.shape[:2]
    small = cv2.resize(img, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
    buffer = io.BytesIO()
    Image.fromarray(small).save(buffer, "JPEG", quality=int(rng.integers(50, 91)))
    buffer.seek(0)
    return Image.open(buffer).convert("RGB")


def simulate_photo(card: Image.Image, rng: np.random.Generator, corner_jitter: float = 0.04) -> Image.Image:
    """One realistic crop of `card`, as the card detector would hand it to identify()."""
    img = np.asarray(card.convert("RGB"))
    if img.shape[1] > img.shape[0]:  # landscape card: the detector stands it on its side
        img = np.rot90(img, k=int(rng.choice([1, 3])))
    if rng.random() < 0.25:  # a quarter of cards are photographed upside down
        img = np.rot90(img, k=2)
    img = perspective(np.ascontiguousarray(img), rng, corner_jitter)
    img = lighting(img, rng)
    if rng.random() < 0.5:
        img = glare(img, rng)
    img = blur_and_noise(img, rng)
    return low_resolution_jpeg(img, rng)


# --- Whole photos with several cards, for benchmarking detection -------------

SCENE_SIZE = (1600, 1200)  # width, height: a 4:3 phone photo, already shrunk


def table(rng: np.random.Generator, light: bool) -> np.ndarray:
    """A plain table surface: one colour, a gentle gradient and some texture."""
    w, h = SCENE_SIZE
    base = rng.uniform(170, 235, size=3) if light else rng.uniform(15, 70, size=3)
    ys, xs = np.mgrid[0:h, 0:w]
    gradient = 1 + rng.uniform(-0.15, 0.15) * (xs / w - 0.5) + rng.uniform(-0.15, 0.15) * (ys / h - 0.5)
    texture = cv2.GaussianBlur(rng.normal(0, 8, size=(h, w)).astype(np.float32), (0, 0), 3)
    surface: np.ndarray = np.clip(base[None, None, :] * gradient[..., None] + texture[..., None], 0, 255)
    return surface.astype(np.uint8)


def place_card(scene: np.ndarray, card: np.ndarray, corners: np.ndarray) -> None:
    """Draw `card` onto `scene` so its corners land on `corners` (clockwise from top-left)."""
    h, w = card.shape[:2]
    src = np.array([[0, 0], [w, 0], [w, h], [0, h]], dtype=np.float32)
    matrix = cv2.getPerspectiveTransform(src, corners.astype(np.float32))
    size = (scene.shape[1], scene.shape[0])
    warped = cv2.warpPerspective(card, matrix, size)
    mask = cv2.warpPerspective(np.full((h, w), 255, np.uint8), matrix, size)
    scene[mask > 0] = warped[mask > 0]


def card_corners(rng: np.random.Generator, cell: tuple[float, float, float, float], card_hw: tuple[int, int]) -> np.ndarray:
    """Corners of one card placed inside a grid cell (x, y, width, height): random size, angle and offset."""
    x, y, cw, ch = cell
    h, w = card_hw
    angle = rng.uniform(-25, 25) + (90 if rng.random() < 0.15 else 0)  # some cards lie sideways
    theta = np.radians(angle)
    # Largest scale at which the rotated card still fits in the cell, then a bit smaller.
    fit_w = abs(w * np.cos(theta)) + abs(h * np.sin(theta))
    fit_h = abs(w * np.sin(theta)) + abs(h * np.cos(theta))
    scale = min(cw / fit_w, ch / fit_h) * rng.uniform(0.7, 0.92)
    centre = np.array([x + cw / 2, y + ch / 2]) + rng.uniform(-0.05, 0.05, size=2) * [cw, ch]
    half = np.array([[-w, -h], [w, -h], [w, h], [-w, h]], dtype=np.float64) / 2 * scale
    rotation = np.array([[np.cos(theta), -np.sin(theta)], [np.sin(theta), np.cos(theta)]])
    corners: np.ndarray = half @ rotation.T + centre
    return corners.astype(np.float32)


def simulate_scene(
    cards: list[Image.Image], rng: np.random.Generator, light_table: bool
) -> tuple[Image.Image, list[np.ndarray]]:
    """A photo of up to 6 cards on a table, plus each card's true corners in the photo.

    Cards are placed in separate cells of a 3x2 grid, so they never overlap
    (the app will ask users not to overlap cards).
    """
    if len(cards) > 6:
        raise ValueError("at most 6 cards per scene")
    w, h = SCENE_SIZE
    scene = table(rng, light_table)
    cells = [(col * w / 3, row * h / 2, w / 3, h / 2) for row in range(2) for col in range(3)]
    chosen = rng.choice(len(cells), size=len(cards), replace=False)
    truth = []
    for card, cell_index in zip(cards, chosen):
        img = np.asarray(card.convert("RGB"))
        if rng.random() < 0.25:
            img = np.ascontiguousarray(np.rot90(img, k=2))  # upside down
        corners = card_corners(rng, cells[int(cell_index)], img.shape[:2])
        place_card(scene, img, corners)
        truth.append(corners)
    scene = lighting(scene, rng)
    if rng.random() < 0.5:
        scene = glare(scene, rng)
    scene = blur_and_noise(scene, rng)
    buffer = io.BytesIO()
    Image.fromarray(scene).save(buffer, "JPEG", quality=int(rng.integers(60, 91)))
    buffer.seek(0)
    return Image.open(buffer).convert("RGB"), truth
