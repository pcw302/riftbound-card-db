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

Reproducibility note for anyone editing this file: the random choices must stay
in the same order. Drawing one number earlier or later (or one more or fewer)
changes every photo after it, and with them the benchmark results.

Most functions work on whole images at once with NumPy (np.mgrid gives every
pixel's row and column, and a formula then runs on all pixels together). A
Python loop over the ~2 million pixels of a photo would take seconds per image.
"""

import io

import cv2
import numpy as np
from PIL import Image

from riftbound_card_db.vision.detect import OUTPUT_SIZE, rectangle_corners


def perspective(card: np.ndarray, rng: np.random.Generator, corner_jitter: float) -> np.ndarray:
    """Warp the card as if seen at a slight angle, with imperfect detected corners."""
    h, w = card.shape[:2]
    out_w, out_h = OUTPUT_SIZE
    if w > h:  # a landscape card (only when kept landscape): keep its shape
        out_w, out_h = out_h, out_w
    src = rectangle_corners(w, h)
    dst = rectangle_corners(out_w, out_h)
    # Move each corner by up to corner_jitter (a share of the card's width/height) in x and y.
    jitter = rng.uniform(-corner_jitter, corner_jitter, size=(4, 2)).astype(np.float32)
    dst += jitter * [out_w, out_h]
    matrix = cv2.getPerspectiveTransform(src, dst)
    table_colour = tuple(int(c) for c in rng.integers(20, 90, size=3))  # dark-ish table colour around the card
    return cv2.warpPerspective(card, matrix, (out_w, out_h), borderMode=cv2.BORDER_CONSTANT, borderValue=table_colour)


def lighting(img: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    """Overall brightness, contrast and colour cast, plus a soft shadow gradient."""
    contrast = rng.uniform(0.8, 1.1)
    brightness = rng.uniform(0.6, 1.25)
    colour_cast = rng.uniform(0.9, 1.1, size=3)  # warm/cool light: one factor per RGB channel
    shadow_angle = rng.uniform(0, 2 * np.pi)  # direction the shadow falls across the card
    shadow_strength = rng.uniform(0, 0.4)  # up to 40% darker on the dark side

    out = img.astype(np.float32)
    out = (out - 128) * contrast + 128  # stretch or squash the brightness around mid-grey
    out *= brightness
    out *= colour_cast
    h, w = out.shape[:2]
    ys, xs = np.mgrid[0:h, 0:w]  # two h x w arrays: each pixel's row and column number
    # Each pixel's position along the shadow direction: about -0.7 on one side to +0.7 on the other.
    ramp = (xs / w - 0.5) * np.cos(shadow_angle) + (ys / h - 0.5) * np.sin(shadow_angle)
    # (ramp + 0.7) / 1.4 goes from 0 to 1 across the card.
    darkening = shadow_strength * (ramp + 0.7) / 1.4
    out *= (1 - darkening)[..., None]  # [..., None] adds a channel axis: same factor for R, G and B
    return np.clip(out, 0, 255).astype(np.uint8)  # clip: keep values in the 0-255 a uint8 can hold


def glare(img: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    """A soft white reflection somewhere on the card."""
    h, w = img.shape[:2]
    centre_x = rng.uniform(0, w)
    centre_y = rng.uniform(0, h)
    radius_x = rng.uniform(0.1, 0.35) * w
    radius_y = rng.uniform(0.05, 0.2) * h
    ys, xs = np.mgrid[0:h, 0:w]
    # Gaussian "blob": exp(-(dx^2 + dy^2)) is 1 at the centre and about 0.37 one radius away.
    blob = np.exp(-(((xs - centre_x) / radius_x) ** 2 + ((ys - centre_y) / radius_y) ** 2))
    strength = rng.uniform(0.3, 0.7)
    alpha: np.ndarray = (blob * strength)[..., None]  # how much of each pixel becomes white
    blended: np.ndarray = img * (1 - alpha) + 255 * alpha  # mix the card towards white
    return blended.astype(np.uint8)


def blur_and_noise(img: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    """Slight blur (focus or hand shake), then random sensor noise on every pixel."""
    sigma = rng.uniform(0, 1.5)
    if sigma > 0.3:  # very small blurs are skipped
        img = cv2.GaussianBlur(img, (0, 0), sigma)
    noise_level = rng.uniform(0, 6)
    noise = rng.normal(0, noise_level, size=img.shape)
    return np.clip(img + noise, 0, 255).astype(np.uint8)


def camera_effects(img: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    """What every simulated photo goes through: lighting, glare half the time, blur and noise."""
    img = lighting(img, rng)
    if rng.random() < 0.5:
        img = glare(img, rng)
    return blur_and_noise(img, rng)


def jpeg_round_trip(img: np.ndarray, quality: int) -> Image.Image:
    """Save as JPEG in memory and load it back, so the image gets real JPEG artefacts."""
    buffer = io.BytesIO()
    Image.fromarray(img).save(buffer, "JPEG", quality=quality)
    buffer.seek(0)
    return Image.open(buffer).convert("RGB")


def low_resolution_jpeg(img: np.ndarray, rng: np.random.Generator) -> Image.Image:
    scale = rng.uniform(0.5, 1.0)
    h, w = img.shape[:2]
    small = cv2.resize(img, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
    quality = int(rng.integers(50, 91))
    return jpeg_round_trip(small, quality)


def simulate_photo(
    card: Image.Image,
    rng: np.random.Generator,
    corner_jitter: float = 0.04,
    turn_like_detector: bool = True,
) -> Image.Image:
    """One realistic crop of `card`, as the card detector would hand it to identify().

    turn_like_detector=False keeps the card the right way up (and landscape cards
    landscape): that's how identify() ends up looking at it after trying all four
    rotations, so it's what the identification layer trains on. (False skips two
    random draws, but True, the default, draws exactly as before.)
    """
    img = np.asarray(card.convert("RGB"))
    if turn_like_detector:
        if img.shape[1] > img.shape[0]:  # landscape card: the detector stands it on its side
            img = np.rot90(img, k=int(rng.choice([1, 3])))  # turned 90 degrees one way or the other
        if rng.random() < 0.25:  # a quarter of cards are photographed upside down
            img = np.rot90(img, k=2)
    img = perspective(np.ascontiguousarray(img), rng, corner_jitter)
    img = camera_effects(img, rng)
    return low_resolution_jpeg(img, rng)


# --- Tough single-card photos: foil cards and tiny cards ----------------------
# The first image found online (18 foil cards at about 190 px tall each) showed two
# things simulate_photo() doesn't imitate: the rainbow shine of foil cards, and cards
# that are tiny in the photo. These are used to train the identification layer
# (train_identifier.py). simulate_photo() itself is unchanged, so the existing
# benchmark photos stay exactly the same.


def foil(img: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    """A holographic rainbow shine across the card, in diagonal bands."""
    h, w = img.shape[:2]
    angle = rng.uniform(0, np.pi)
    ys, xs = np.mgrid[0:h, 0:w]
    # Distance along the band direction, as a fraction of the card size.
    position = (xs * np.cos(angle) + ys * np.sin(angle)) / max(h, w)
    band_count = rng.uniform(1.5, 4.0)
    colour_position = (position * band_count + rng.uniform(0, 1)) % 1.0  # 0..1, repeating
    hue = (colour_position * 180).astype(np.uint8)  # OpenCV's hue goes from 0 to 179
    saturation = np.full_like(hue, 200)
    value = np.full_like(hue, 255)
    rainbow_hsv = np.stack([hue, saturation, value], axis=-1)
    rainbow: np.ndarray = cv2.cvtColor(rainbow_hsv, cv2.COLOR_HSV2RGB).astype(np.float32)
    strength = rng.uniform(0.15, 0.45)  # how strong the shine is
    blended: np.ndarray = np.clip(img * (1 - strength) + rainbow * strength, 0, 255)
    return blended.astype(np.uint8)


def simulate_tough_photo(card: Image.Image, rng: np.random.Generator, turn_like_detector: bool = True) -> Image.Image:
    """Like simulate_photo, but often foil, and with the card only 110-260 px tall in the photo."""
    img = np.asarray(card.convert("RGB"))
    if turn_like_detector:
        if img.shape[1] > img.shape[0]:  # landscape card: the detector stands it on its side
            img = np.rot90(img, k=int(rng.choice([1, 3])))
        if rng.random() < 0.25:  # a quarter of cards are photographed upside down
            img = np.rot90(img, k=2)
    img = perspective(np.ascontiguousarray(img), rng, corner_jitter=0.04)
    if rng.random() < 0.6:  # most cards in such photos are foil
        img = foil(img, rng)
    img = camera_effects(img, rng)
    # The card is tiny in the photo, and the photo is JPEG-compressed...
    height = int(rng.uniform(110, 260))
    width = int(height * img.shape[1] / img.shape[0])
    tiny = cv2.resize(img, (width, height), interpolation=cv2.INTER_AREA)
    blurry = jpeg_round_trip(tiny, int(rng.integers(40, 86)))
    # ...and the card detector's flattening step enlarges it back to the normal crop size.
    if blurry.width > blurry.height:  # a landscape card kept landscape
        return blurry.resize((OUTPUT_SIZE[1], OUTPUT_SIZE[0]), Image.Resampling.BICUBIC)
    return blurry.resize(OUTPUT_SIZE, Image.Resampling.BICUBIC)


# --- Whole photos with several cards, for benchmarking detection -------------

SCENE_SIZE = (1600, 1200)  # width, height: a 4:3 phone photo, already shrunk


def table(rng: np.random.Generator, light: bool) -> np.ndarray:
    """A plain table surface: one colour, a gentle gradient and some texture."""
    w, h = SCENE_SIZE
    if light:
        base = rng.uniform(170, 235, size=3)
    else:
        base = rng.uniform(15, 70, size=3)
    tilt_x = rng.uniform(-0.15, 0.15)  # how much brighter/darker the table gets from left to right
    tilt_y = rng.uniform(-0.15, 0.15)  # ... and from top to bottom
    ys, xs = np.mgrid[0:h, 0:w]
    gradient = 1 + tilt_x * (xs / w - 0.5) + tilt_y * (ys / h - 0.5)
    texture = cv2.GaussianBlur(rng.normal(0, 8, size=(h, w)).astype(np.float32), (0, 0), 3)
    # `None` adds an axis so the shapes fit together ("broadcasting"):
    # (1, 1, 3) colour x (h, w, 1) gradient + (h, w, 1) texture -> (h, w, 3) image.
    table_image: np.ndarray = np.clip(base[None, None, :] * gradient[..., None] + texture[..., None], 0, 255)
    return table_image.astype(np.uint8)


def place_card(scene: np.ndarray, card: np.ndarray, corners: np.ndarray) -> None:
    """Draw `card` onto `scene` so its corners land on `corners` (clockwise from top-left)."""
    h, w = card.shape[:2]
    src = rectangle_corners(w, h)
    matrix = cv2.getPerspectiveTransform(src, corners.astype(np.float32))
    size = (scene.shape[1], scene.shape[0])
    warped = cv2.warpPerspective(card, matrix, size)
    mask = cv2.warpPerspective(np.full((h, w), 255, np.uint8), matrix, size)  # where the card lands
    scene[mask > 0] = warped[mask > 0]  # copy only the pixels where the card is


def rotated_rectangle(width: float, height: float, scale: float, angle: float, centre: np.ndarray) -> np.ndarray:
    """Corners (clockwise from top-left) of a width x height rectangle, scaled,
    turned by `angle` radians and moved to `centre`."""
    # Corners relative to the centre, before turning.
    half = np.array([[-width, -height], [width, -height], [width, height], [-width, height]], dtype=np.float64) / 2 * scale
    # Standard 2-D rotation matrix. Each corner is a row, so multiply by its transpose.
    rotation = np.array([[np.cos(angle), -np.sin(angle)], [np.sin(angle), np.cos(angle)]])
    corners: np.ndarray = half @ rotation.T + centre
    return corners.astype(np.float32)


def card_corners(rng: np.random.Generator, cell: tuple[float, float, float, float], card_hw: tuple[int, int]) -> np.ndarray:
    """Corners of one card placed inside a grid cell (x, y, width, height): random size, angle and offset."""
    cell_x, cell_y, cell_w, cell_h = cell
    card_h, card_w = card_hw
    degrees = rng.uniform(-25, 25)
    if rng.random() < 0.15:  # some cards lie sideways
        degrees += 90
    theta = np.radians(degrees)
    # Width and height of the turned card's bounding box at scale 1 ...
    fit_w = abs(card_w * np.cos(theta)) + abs(card_h * np.sin(theta))
    fit_h = abs(card_w * np.sin(theta)) + abs(card_h * np.cos(theta))
    # ... so this is the largest scale at which it still fits the cell; then 70-92% of that.
    scale = min(cell_w / fit_w, cell_h / fit_h) * rng.uniform(0.7, 0.92)
    cell_centre = np.array([cell_x + cell_w / 2, cell_y + cell_h / 2])
    offset = rng.uniform(-0.05, 0.05, size=2) * [cell_w, cell_h]  # up to 5% off-centre
    return rotated_rectangle(card_w, card_h, scale, theta, cell_centre + offset)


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
    cells = []  # 3 columns x 2 rows, as (x, y, width, height), row by row
    for row in range(2):
        for col in range(3):
            cells.append((col * w / 3, row * h / 2, w / 3, h / 2))
    chosen_cells = rng.choice(len(cells), size=len(cards), replace=False)  # a different cell for each card
    true_corners = []
    for card, cell_number in zip(cards, chosen_cells):
        img = np.asarray(card.convert("RGB"))
        if rng.random() < 0.25:
            img = np.ascontiguousarray(np.rot90(img, k=2))  # upside down
        corners = card_corners(rng, cells[int(cell_number)], img.shape[:2])
        place_card(scene, img, corners)
        true_corners.append(corners)
    scene = camera_effects(scene, rng)
    quality = int(rng.integers(60, 91))
    return jpeg_round_trip(scene, quality), true_corners


# --- Realistic photos: playmats, clutter, touching cards -----------------------
# The first real photo tested (2026-10) had two touching cards, a wooden table
# and a mouse at the edges, none of which simulate_scene() above produces. These
# scenes are used to train the AI card detector and to benchmark it fairly.

PLAYMAT_COLOURS = [(30, 110, 80), (25, 60, 120), (20, 20, 25), (70, 70, 75), (90, 30, 35), (200, 195, 185)]
CLUTTER_COLOURS = [(15, 15, 20), (40, 40, 45), (180, 180, 185), (120, 90, 60), (200, 160, 130)]


def wood(rng: np.random.Generator, size: tuple[int, int]) -> np.ndarray:
    """Brown surface with stretched noise for a wood-grain look."""
    w, h = size
    red = rng.uniform(70, 140)
    green = rng.uniform(45, 90)
    blue = rng.uniform(25, 55)
    base = np.array([red, green, blue])
    # Noise only 6 columns wide, stretched to the full width, becomes long horizontal streaks.
    grain = cv2.resize(rng.normal(0, 18, size=(h // 8 + 1, 6)).astype(np.float32), (w, h))
    surface: np.ndarray = np.clip(base[None, None, :] + grain[..., None], 0, 255)
    return surface.astype(np.uint8)


def show_wood_along_one_edge(out: np.ndarray, rng: np.random.Generator, size: tuple[int, int]) -> None:
    """Replace a 3-12% strip along one random edge of `out` with wood (changes `out` in place)."""
    w, h = size
    wood_table = wood(rng, size)
    edge = int(rng.integers(4))  # 0 = left, 1 = right, 2 = top, 3 = bottom
    # Left/right strips are a share of the width, top/bottom strips a share of the height.
    strip = int(rng.uniform(0.03, 0.12) * (w if edge < 2 else h))
    if edge == 0:
        out[:, :strip] = wood_table[:, :strip]
    elif edge == 1:
        out[:, w - strip:] = wood_table[:, w - strip:]
    elif edge == 2:
        out[:strip] = wood_table[:strip]
    else:
        out[h - strip:] = wood_table[h - strip:]


def surface(rng: np.random.Generator, size: tuple[int, int]) -> np.ndarray:
    """A playmat (sometimes not filling the frame, with wood beyond it), a wooden table, or a light table."""
    w, h = size
    # "mat" is listed twice: 50% playmat, 25% wooden table, 25% light table.
    kind = rng.choice(["mat", "mat", "wood", "light"])
    if kind == "wood":
        return wood(rng, size)
    if kind == "mat":
        palette_number = int(rng.integers(len(PLAYMAT_COLOURS)))
        colour = np.array(PLAYMAT_COLOURS[palette_number])
    else:
        colour = np.array(rng.uniform(175, 235, 3))  # light table: a random pale colour
    texture = cv2.GaussianBlur(rng.normal(0, 6, size=(h, w)).astype(np.float32), (0, 0), 2)
    brightness = rng.uniform(0.85, 1.15)
    mat: np.ndarray = np.clip(colour[None, None, :] * brightness + texture[..., None], 0, 255)
    out = mat.astype(np.uint8)
    if kind == "mat" and rng.random() < 0.5:  # half the time the mat ends before the photo does
        show_wood_along_one_edge(out, rng, size)
    return out


def add_clutter(scene: np.ndarray, rng: np.random.Generator) -> None:
    """0-3 objects poking into the photo from its edges (a mouse, a hand, a box...)."""
    h, w = scene.shape[:2]
    for _ in range(int(rng.integers(0, 4))):
        palette_number = int(rng.integers(len(CLUTTER_COLOURS)))
        colour = tuple(int(c) for c in CLUTTER_COLOURS[palette_number])
        edge = int(rng.integers(4))  # 0 = left, 1 = right, 2 = top, 3 = bottom
        along = rng.uniform(0.1, 0.9)  # how far along that edge
        # The object's centre sits on the photo's edge, so only part of it shows.
        if edge == 0:
            centre_x, centre_y = 0.0, along * h
        elif edge == 1:
            centre_x, centre_y = float(w), along * h
        elif edge == 2:
            centre_x, centre_y = along * w, 0.0
        else:
            centre_x, centre_y = along * w, float(h)
        half_w = int(rng.uniform(0.05, 0.15) * w)
        half_h = int(rng.uniform(0.04, 0.12) * h)
        if rng.random() < 0.5:  # a filled ellipse
            angle = rng.uniform(0, 180)
            cv2.ellipse(scene, (int(centre_x), int(centre_y)), (half_w, half_h), angle, 0, 360, colour, -1)
        else:  # a filled, turned box
            angle = rng.uniform(0, 90)
            box = cv2.boxPoints(((centre_x, centre_y), (2.0 * half_w, 2.0 * half_h), angle))
            cv2.fillConvexPoly(scene, box.astype(np.int32), colour)


def rounded_mask(h: int, w: int) -> np.ndarray:
    """A card-shaped mask with rounded corners (real cards' corners are rounded, the images' are not)."""
    radius = int(0.045 * w)
    mask = np.zeros((h, w), np.uint8)
    # Two overlapping rectangles cover everything except the four corner squares ...
    cv2.rectangle(mask, (radius, 0), (w - radius, h), 255, -1)
    cv2.rectangle(mask, (0, radius), (w, h - radius), 255, -1)
    # ... and a circle in each corner square rounds it off.
    for cx, cy in [(radius, radius), (w - radius, radius), (radius, h - radius), (w - radius, h - radius)]:
        cv2.circle(mask, (cx, cy), radius, 255, -1)
    return mask


def place_rounded_card(scene: np.ndarray, card: np.ndarray, corners: np.ndarray) -> None:
    """Like place_card, but with rounded corners."""
    h, w = card.shape[:2]
    src = rectangle_corners(w, h)
    matrix = cv2.getPerspectiveTransform(src, corners.astype(np.float32))
    size = (scene.shape[1], scene.shape[0])
    warped = cv2.warpPerspective(card, matrix, size)
    mask = cv2.warpPerspective(rounded_mask(h, w), matrix, size)
    # The warp blurs the mask's rounded edge, so take a pixel when it is mostly card (> 127).
    scene[mask > 127] = warped[mask > 127]


def overlap_share(a: np.ndarray, b: np.ndarray) -> float:
    """How much of the smaller of two convex outlines is covered by the other (0-1)."""
    # intersectConvexConvex returns (overlap area, overlap outline); only the area is needed.
    intersection, _ = cv2.intersectConvexConvex(a.astype(np.float32), b.astype(np.float32))
    return float(intersection) / min(float(cv2.contourArea(a)), float(cv2.contourArea(b)))


def random_card_corners(rng: np.random.Generator, size: tuple[int, int], card_hw: tuple[int, int],
                        near: np.ndarray | None) -> np.ndarray:
    """Corners for one card: random size and angle; next to `near` (touching) if given."""
    photo_w, photo_h = size
    card_h, card_w = card_hw
    # Card height = 25-53% of the photo's short side (0.18-0.38 x 1.4).
    height = rng.uniform(0.18, 0.38) * min(photo_w, photo_h) * 1.4
    scale = height / card_h
    degrees = rng.normal(0, 12)  # most cards are only slightly turned ...
    if rng.random() < 0.1:  # ... but 10% lie sideways
        degrees += 90
    angle = np.radians(degrees)
    if near is None:
        # Anywhere in the middle 70% of the photo.
        centre = rng.uniform([0.15 * photo_w, 0.15 * photo_h], [0.85 * photo_w, 0.85 * photo_h])
    else:
        # Put it beside the other card, so the two touch or nearly touch: move one
        # card-width (along its top side, corner 0 -> 1) or one card-height (along its
        # left side, corner 0 -> 3) away from the other card's centre.
        if rng.random() < 0.7:
            side = near[1] - near[0]
        else:
            side = near[3] - near[0]
        gap = rng.uniform(-0.03, 0.03)  # negative = slight overlap
        direction = rng.choice([-1, 1])  # right/below it, or left/above it
        centre = near.mean(axis=0) + side * (1 + gap) * direction
    return rotated_rectangle(card_w, card_h, scale, angle, centre)


def inside_photo(corners: np.ndarray, width: int, height: int, margin: int = 5) -> bool:
    """True if every corner is more than `margin` pixels inside the photo."""
    xs = corners[:, 0]
    ys = corners[:, 1]
    inside_x = (xs > margin).all() and (xs < width - margin).all()
    inside_y = (ys > margin).all() and (ys < height - margin).all()
    return bool(inside_x and inside_y)


def find_free_spot(
    rng: np.random.Generator, size: tuple[int, int], card_hw: tuple[int, int], placed: list[np.ndarray]
) -> np.ndarray | None:
    """Corners for a new card that stays inside the photo and covers at most 15% of
    any placed card (or is 15% covered by one). None if 30 random tries all fail."""
    width, height = size
    for _attempt in range(30):
        near = None
        if placed and rng.random() < 0.4:  # 40% of tries: right next to a card already placed
            near = placed[int(rng.integers(len(placed)))]
        corners = random_card_corners(rng, size, card_hw, near)
        if inside_photo(corners, width, height) and all(overlap_share(corners, other) <= 0.15 for other in placed):
            return corners
    return None


def simulate_realistic_scene(
    cards: list[Image.Image], rng: np.random.Generator
) -> tuple[Image.Image, list[np.ndarray], list[int]]:
    """A phone-like photo of the given cards, each placed card's true corners, and which
    of `cards` were placed (a card is left out if no free spot is found for it).

    Cards may touch or overlap slightly (at most 15% of a card is covered), the
    surface varies, and clutter pokes in from the edges.
    """
    if rng.random() < 0.5:
        size = (1600, 1200)  # landscape photo (same as SCENE_SIZE)
    else:
        size = (1200, 1600)  # portrait photo
    scene = surface(rng, size)
    add_clutter(scene, rng)
    placed: list[np.ndarray] = []
    kept: list[int] = []
    for card_number, card in enumerate(cards):
        img = np.asarray(card.convert("RGB"))
        if rng.random() < 0.25:  # a quarter of cards lie upside down
            img = np.ascontiguousarray(np.rot90(img, k=2))
        corners = find_free_spot(rng, size, img.shape[:2], placed)
        if corners is None:
            continue  # no room for this card; `kept` tells the caller it was left out
        place_rounded_card(scene, img, corners)
        placed.append(corners)
        kept.append(card_number)
    scene = camera_effects(scene, rng)
    quality = int(rng.integers(60, 91))
    return jpeg_round_trip(scene, quality), placed, kept
