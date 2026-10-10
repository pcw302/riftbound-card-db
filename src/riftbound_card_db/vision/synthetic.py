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

OUTPUT_SIZE = (372, 520)  # width, height: what the card detector will produce (portrait)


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
