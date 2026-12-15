"""Draw the project's pipeline diagrams for slides (1920×1080, the app's dark colours).

Run:  uv run --with cairosvg python docs/diagrams/make_diagrams.py
Writes an .svg (sharp at any size; PowerPoint and Google Slides accept it) and a .png
of each diagram next to this file. Text widths are measured with Pillow so a line that
would spill out of its box is reported instead of being found on the projector.
"""

from dataclasses import dataclass, field
from pathlib import Path
from xml.sax.saxutils import escape

from PIL import ImageFont

OUT_DIR = Path(__file__).resolve().parent
W, H = 1920, 1080

# Colours from design/tokens.css, so the slides match the web app.
BG = "#0f1117"
SURFACE = "#161a23"
SURFACE_2 = "#1e2330"
BORDER = "#2b3243"
TEXT = "#e8ebf2"
MUTED = "#9aa3b5"
ACCENT = "#8b7cf6"
CODE = "#c9c2ff"
SUCCESS = "#4ade80"
WARNING = "#fbbf24"
DANGER = "#f87171"
BLUE = "#4aa3f0"
GREEN = "#4fc38a"
ORANGE = "#f59a3d"
PURPLE = "#b36bf0"
GOLD = "#e8c547"

FONT = "Lato, 'Segoe UI', Arial, sans-serif"
MONO = "'Ubuntu Sans Mono', Consolas, 'Courier New', monospace"
MEASURE = {
    (False, "bold"): "/usr/share/fonts/truetype/lato/Lato-Bold.ttf",
    (False, "normal"): "/usr/share/fonts/truetype/lato/Lato-Regular.ttf",
    (True, "normal"): "/usr/share/fonts/truetype/ubuntu/UbuntuSansMono[wght].ttf",
}
PAD = 24  # space inside a box, on each side


def text_width(s: str, size: int, weight: str = "normal", mono: bool = False) -> float:
    path = MEASURE.get((mono, weight), MEASURE[(mono, "normal")])
    return ImageFont.truetype(path, size).getlength(s)


@dataclass
class Diagram:
    name: str
    parts: list[str] = field(default_factory=list)
    overflows: list[str] = field(default_factory=list)

    def add(self, svg: str) -> None:
        self.parts.append(svg)

    def check_fits(self, s: str, size: int, room: float, weight: str = "normal", mono: bool = False) -> None:
        if text_width(s, size, weight, mono) > room:
            self.overflows.append(f"{self.name}: {s!r} is wider than {room:.0f} px")

    def svg(self) -> str:
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}">\n'
            "<defs>"
            f'<marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
            f'<path d="M0,0 L10,5 L0,10 z" fill="{MUTED}"/></marker>'
            f'<marker id="arrow-accent" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
            f'<path d="M0,0 L10,5 L0,10 z" fill="{ACCENT}"/></marker>'
            "</defs>\n"
            f'<rect width="{W}" height="{H}" fill="{BG}"/>\n' + "\n".join(self.parts) + "\n</svg>\n"
        )


def text(
    d: Diagram, x: float, y: float, s: str, size: int = 22, colour: str = TEXT,
    weight: str = "normal", anchor: str = "start", mono: bool = False, spacing: float = 0,
) -> None:
    family = MONO if mono else FONT
    d.add(
        f'<text x="{x}" y="{y}" font-family="{family}" font-size="{size}" font-weight="{weight}" '
        f'fill="{colour}" text-anchor="{anchor}" letter-spacing="{spacing}">{escape(s)}</text>'
    )


def heading(d: Diagram, title: str, subtitle: str) -> None:
    text(d, 100, 105, title, 50, TEXT, "bold")
    text(d, 100, 152, subtitle, 25, MUTED)


def lane_label(d: Diagram, x: float, y: float, s: str, colour: str = ACCENT) -> None:
    text(d, x, y, s.upper(), 19, colour, "bold", spacing=2.5)


def body_lines(d: Diagram, x: float, y: float, w: float, lines: list[str], size: int = 22, gap: int = 32) -> None:
    """Lines starting with '$' are code (monospace); lines starting with '+' are highlighted."""
    for i, line in enumerate(lines):
        mono, colour, weight = False, MUTED, "normal"
        if line.startswith("$"):
            line, mono, colour = line[1:], True, CODE
        elif line.startswith("+"):
            line, colour, weight = line[1:], TEXT, "bold"
        d.check_fits(line, size, w - 2 * PAD, weight, mono)
        text(d, x + PAD, y + i * gap, line, size, colour, weight, mono=mono)


def box(
    d: Diagram, x: float, y: float, w: float, h: float, title: str, lines: list[str],
    colour: str = ACCENT, step: str | None = None, title_size: int = 29, fill: str = SURFACE,
) -> None:
    d.add(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="16" fill="{fill}" stroke="{BORDER}" stroke-width="2"/>')
    d.add(f'<rect x="{x}" y="{y}" width="{w}" height="8" rx="4" fill="{colour}"/>')
    title_x = x + PAD
    if step is not None:
        d.add(f'<circle cx="{x + PAD + 19}" cy="{y + 49}" r="19" fill="{colour}"/>')
        text(d, x + PAD + 19, y + 57, step, 22, BG, "bold", "middle")
        title_x += 50
    d.check_fits(title, title_size, x + w - PAD - title_x, "bold")
    text(d, title_x, y + 59, title, title_size, TEXT, "bold")
    body_lines(d, x, y + 104, w, lines)


def store(d: Diagram, x: float, y: float, w: float, h: float, title: str, lines: list[str], colour: str = ACCENT) -> None:
    """A database drawn as a cylinder."""
    ry = 22
    d.add(
        f'<path d="M{x},{y + ry} L{x},{y + h - ry} A{w / 2},{ry} 0 0 0 {x + w},{y + h - ry} '
        f'L{x + w},{y + ry}" fill="{SURFACE}" stroke="{colour}" stroke-width="3"/>'
    )
    d.add(f'<ellipse cx="{x + w / 2}" cy="{y + ry}" rx="{w / 2}" ry="{ry}" fill="{SURFACE_2}" stroke="{colour}" stroke-width="3"/>')
    d.check_fits(title, 28, w - 2 * PAD, mono=True)
    text(d, x + w / 2, y + ry + 64, title, 28, CODE, anchor="middle", mono=True)
    for i, line in enumerate(lines):
        d.check_fits(line, 21, w - 2 * PAD)
        text(d, x + w / 2, y + ry + 104 + i * 30, line, 21, MUTED, anchor="middle")


def chip(d: Diagram, x: float, y: float, w: float, s: str, colour: str = CODE, mono: bool = True) -> None:
    d.add(f'<rect x="{x}" y="{y}" width="{w}" height="50" rx="10" fill="{SURFACE_2}" stroke="{BORDER}" stroke-width="2"/>')
    d.check_fits(s, 22, w - 24, mono=mono)
    text(d, x + w / 2, y + 33, s, 22, colour, anchor="middle", mono=mono)


def arrow(
    d: Diagram, points: list[tuple[float, float]], label: str | None = None,
    label_at: tuple[float, float] | None = None, accent: bool = False, dashed: bool = False,
) -> None:
    colour, marker = (ACCENT, "arrow-accent") if accent else (MUTED, "arrow")
    path = " ".join(f"{'M' if i == 0 else 'L'}{px},{py}" for i, (px, py) in enumerate(points))
    dash = ' stroke-dasharray="10 8"' if dashed else ""
    d.add(
        f'<path d="{path}" fill="none" stroke="{colour}" stroke-width="3.5"{dash} '
        f'stroke-linejoin="round" marker-end="url(#{marker})"/>'
    )
    if label and label_at:
        lw = text_width(label, 19) + 20
        lx, ly = label_at
        d.add(f'<rect x="{lx - lw / 2}" y="{ly - 21}" width="{lw}" height="30" rx="8" fill="{BG}"/>')
        text(d, lx, ly, label, 19, colour if accent else MUTED, anchor="middle")


def footer(d: Diagram, y: float, s: str, command: str | None = None) -> None:
    d.add(f'<rect x="100" y="{y}" width="1720" height="74" rx="16" fill="{SURFACE_2}"/>')
    if command:
        text(d, 130, y + 46, s, 23, MUTED)
        text(d, 1790, y + 46, command, 23, CODE, anchor="end", mono=True)
        d.check_fits(s + command, 23, 1600)
    else:
        text(d, 960, y + 46, s, 23, MUTED, anchor="middle")
        d.check_fits(s, 23, 1660)


# ---------------------------------------------------------------------------


def overview() -> Diagram:
    d = Diagram("1-overview")
    heading(d, "Riftbound Card DB: the whole pipeline",
            "Photograph your cards → each one is identified → added to your collection")
    cols = [100, 455, 810, 1165, 1520]
    w = 300

    lane_label(d, 100, 228, "① Build the catalog · when a new set comes out")
    top, h = 248, 200
    box(d, cols[0], top, w, h, "Card sources", ["Riftcodex API, and", "RiftHunt for the", "newest set"], BLUE)
    box(d, cols[1], top, w, h, "Fetch & check", ["Saved untouched,", "checksummed,", "validated"], PURPLE)
    store(d, cols[2], top, w, h, "catalog.db", ["1,555 cards", "9 sets"], GREEN)
    box(d, cols[3], top, w, h, "Card pictures", ["1,406 official", "images, 520 px"], ORANGE)
    box(d, cols[4], top, w, h, "CLIP index", ["512 numbers that", "describe each picture"], GOLD)
    for a, b in zip(cols, cols[1:]):
        arrow(d, [(a + w + 4, top + h / 2), (b - 6, top + h / 2)])

    lane_label(d, 100, 658, "② Scan cards · every photo")
    bot = 678
    box(d, cols[0], bot, w, h, "Phone photo", ["Several cards,", "any angle"], BLUE)
    box(d, cols[1], bot, w, h, "Find the cards", ["AI detector draws", "a box around each"], PURPLE)
    box(d, cols[2], bot, w, h, "Identify", ["Printed code →", "printed name →", "picture"], ACCENT)
    box(d, cols[3], bot, w, h, "Review", ["You confirm, or", "pick the printing"], ORANGE)
    store(d, cols[4], bot, w, h, "collection.db", ["Your cards, decks", "and trades"], GREEN)
    for a, b in zip(cols, cols[1:]):
        arrow(d, [(a + w + 4, bot + h / 2), (b - 6, bot + h / 2)])

    # The catalog feeds identification: names and codes from catalog.db, vectors from the index.
    arrow(d, [(cols[2] + 110, top + h + 4), (cols[2] + 110, bot - 8)], "names & codes", (cols[2] + 110, 575), accent=True)
    arrow(d, [(cols[4] + w / 2, top + h + 4), (cols[4] + w / 2, 560), (cols[2] + 230, 560), (cols[2] + 230, bot - 8)],
          "picture numbers", (cols[4] - 40, 568), accent=True)

    footer(d, 928, "Used from a phone web app (Google sign-in) or the command line  ·  "
                   "share collections, trade cards, build decks")
    return d


def catalog() -> Diagram:
    d = Diagram("2-catalog")
    heading(d, "① Building the card catalog",
            "One command downloads, checks and indexes every official card, reproducibly")
    cols = [100, 455, 810, 1165, 1520]
    w, top, h = 300, 210, 340
    steps = [
        ("Fetch", ["Riftcodex API", "100 cards a page,", "in a fixed order", "and RiftHunt (RAD)", "$offline:", "$data/snapshot/"], BLUE, "data/raw/<time>/"),
        ("Validate", ["Checksums match", "Fields & values OK", "Count = API total", "Ids unique", "Drops 131 stale", "duplicates"], PURPLE, "every problem + fix"),
        ("Build", ["Rebuilt from", "scratch in a .tmp", "file, then swapped", "in when complete", "+1,555 cards, 9 sets"], GREEN, "data/catalog.db"),
        ("Pictures", ["Each image once", "Shrunk to 520 px", "Resumes if", "interrupted", "+1,406 pictures"], ORANGE, "data/images/"),
        ("Index", ["CLIP ViT-B-32:", "512 numbers per", "picture", "Reuses old ones", "Tied to its catalog"], GOLD, "data/index/"),
    ]
    for i, (x, (title, lines, colour, output)) in enumerate(zip(cols, steps)):
        box(d, x, top, w, h, title, lines, colour, step=str(i + 1))
        arrow(d, [(x + w / 2, top + h + 4), (x + w / 2, 606)])
        chip(d, x, 612, w, output, mono=i != 1, colour=CODE if i != 1 else TEXT)
    for a, b in zip(cols, cols[1:]):
        arrow(d, [(a + w + 4, top + h / 2), (b - 6, top + h / 2)])

    lane_label(d, 100, 732, "Prices · also run by update")
    py, ph = 752, 150
    box(d, 100, py, 300, ph, "tcgcsv.com", ["TCGplayer market", "prices, each set"], BLUE)
    box(d, 455, py, 300, ph, "Check & build", ["Unknown finish or", "shrunk list → stop"], PURPLE)
    chip(d, 810, py + 50, 300, "data/prices.db")
    text(d, 960, py + 132, "1,529 of 1,555 cards priced", 20, MUTED, anchor="middle")
    arrow(d, [(404, py + ph / 2), (449, py + ph / 2)])
    arrow(d, [(759, py + ph / 2), (804, py + ph / 2)])

    lane_label(d, 1165, 732, "Safety rules", SUCCESS)
    box(d, 1165, py, 655, ph + 20, "A failed run never breaks anything",
        ["Raw downloads are never edited", "New database swapped in only when complete"], SUCCESS, title_size=27)

    footer(d, 960, "Run whenever a new set is released:", "uv run riftbound-card-db update")
    return d


def scan() -> Diagram:
    d = Diagram("3-scan")
    heading(d, "② Scanning a photo of cards",
            "From one phone photo to cards in your collection, with you checking every answer")
    cols = [50 + i * 310 for i in range(6)]
    w, top, h = 270, 230, 280
    steps = [
        ("Photo", ["JPG, PNG or", "HEIC", "Phone rotation", "applied"], BLUE),
        ("Find cards", ["AI detector", "YOLO11n-OBB", "A tilted box", "around each card"], PURPLE),
        ("Flatten", ["Each box → an", "upright card", "$372 × 520 px", "In reading order"], GREEN),
        ("Identify", ["+1  Printed code", "+2  Printed name", "+3  Picture", "First confident", "answer wins"], ACCENT),
        ("Review", ["Confirm, or pick", "the printing", "Normal / Foil", "Search by name"], ORANGE),
        ("Save", ["Permission check", "One transaction", "$collection.db"], SUCCESS),
    ]
    for i, (x, (title, lines, colour)) in enumerate(zip(cols, steps)):
        box(d, x, top, w, h, title, lines, colour, step=str(i + 1))
    for a, b in zip(cols, cols[1:]):
        arrow(d, [(a + w + 3, top + h / 2), (b - 5, top + h / 2)])

    lane_label(d, 50, 632, "How it performs")
    stats = [("≈ 4 s", "to load the AI models, once at start-up"),
             ("≈ 0.3 s", "per card to read its printed text"),
             ("9 / 9", "cards right on real phone photos")]
    for i, (big, label) in enumerate(stats):
        x = 50 + i * 620
        d.add(f'<rect x="{x}" y="652" width="580" height="160" rx="16" fill="{SURFACE}" stroke="{BORDER}" stroke-width="2"/>')
        text(d, x + 32, 742, big, 64, ACCENT, "bold")
        text(d, x + 32, 784, label, 23, MUTED)
        d.check_fits(label, 23, 520)

    footer(d, 870, "Web: a scan waiting for review is kept in a folder, so refreshing never rescans.",
           "uv run riftbound-card-db scan PHOTO")
    return d


def identify() -> Diagram:
    d = Diagram("4-identify")
    heading(d, "How each card is identified",
            "Three sources of evidence, most reliable first; the first confident answer wins")
    cols = [100, 700, 1300]
    w, top, h = 520, 210, 330
    stages = [
        ("Printed code", ["Only if the card is ≥ 500 px tall", "Read bottom-left with OCR", "+UNL · 125/219  →  unl-125-219",
                          "The /219 total checks the reading", "A “P” marks a promo printing"], BLUE),
        ("Printed name", ["Big text: works on blurry photos", "Forgiving match to catalog names",
                          "+“Ava Achjever”  →  Ava Achiever", "Under 6 letters: exact match only",
                          "Picture orders the printings"], PURPLE),
        ("Picture", ["CLIP turns the card into 512 numbers", "Our trained layer adapts them",
                     "Nearest official picture wins", "Tried at 0°, 90°, 180°, 270°",
                     "Sideways only for battlefields"], GOLD),
    ]
    for i, (x, (title, lines, colour)) in enumerate(zip(cols, stages)):
        box(d, x, top, w, h, title, lines, colour, step=str(i + 1))
    for a, b in zip(cols, cols[1:]):
        arrow(d, [(a + w + 4, top + h / 2), (b - 6, top + h / 2)], "not read", ((a + w + b) / 2, top + h / 2 - 22))

    outcomes = ["Exact card: always confident", "Confident if ≥ 90% similar", "Confident if score ≥ 0.50"]
    oy = 622
    for x, outcome in zip(cols, outcomes):
        arrow(d, [(x + w / 2, top + h + 4), (x + w / 2, oy - 6)], "found", (x + w / 2 + 52, top + h + 44), accent=True)
        d.add(f'<rect x="{x}" y="{oy}" width="{w}" height="90" rx="16" fill="{SURFACE}" stroke="{SUCCESS}" stroke-width="3"/>')
        d.check_fits(outcome, 26, w - 2 * PAD, "bold")
        text(d, x + w / 2, oy + 56, outcome, 26, SUCCESS, "bold", "middle")
        arrow(d, [(x + w / 2, oy + 94), (x + w / 2, 806)])

    d.add(f'<rect x="100" y="812" width="1720" height="130" rx="16" fill="{SURFACE}" stroke="{WARNING}" stroke-width="3"/>')
    text(d, 960, 864, "Review: you have the final say", 30, WARNING, "bold", "middle")
    msg = "Unsure answers ask you  ·  printings that share one picture (normal vs “Metal”) let you choose"
    d.check_fits(msg, 23, 1660)
    text(d, 960, 908, msg, 23, MUTED, anchor="middle")
    return d


def training() -> Diagram:
    d = Diagram("5-training")
    heading(d, "Training and measuring the AI",
            "Real labelled photos are scarce, so both models learn from simulated phone photos")
    box(d, 100, 420, 300, 210, "Official images", ["Every card picture", "in the catalog"], ORANGE)
    box(d, 470, 330, 380, 390, "Photo simulator",
        ["Perspective, glare, foil", "Blur, noise, dim light", "Playmats, clutter,", "overlapping cards",
         "", "+Seeded: same seed,", "+same photos"], PURPLE)
    arrow(d, [(404, 525), (464, 525)])

    tx, tw, th = 940, 440, 300
    box(d, tx, 190, tw, th, "Card detector",
        ["YOLO11n-OBB, pretrained", "1,200 + 200 scene photos", "30 epochs · ≈ 2 h on CPU"], BLUE)
    chip(d, tx + PAD, 190 + th - 74, tw - 2 * PAD, "models/card_detector.pt")
    box(d, tx, 560, tw, th, "Identification layer",
        ["512 × 512 on top of CLIP", "15% of cards held out", "≈ 7 minutes on CPU"], GOLD)
    chip(d, tx + PAD, 560 + th - 74, tw - 2 * PAD, "models/identify_head.npy")
    arrow(d, [(854, 470), (897, 470), (897, 340), (tx - 6, 340)])
    arrow(d, [(854, 580), (897, 580), (897, 710), (tx - 6, 710)])

    box(d, 1470, 280, 350, 480, "Measure",
        ["Simulated photos", "+98.7% right first try", "+100% in the top 3", "",
         "Held-out new cards", "+78.6% → 90.0%", "", "Real photos", "+22 / 22 names"], SUCCESS)
    arrow(d, [(tx + tw + 4, 340), (1464, 340)])
    arrow(d, [(tx + tw + 4, 710), (1464, 710)])

    footer(d, 930, "A new model is only used after --install: training never replaces the committed one on its own.")
    return d


def web() -> Diagram:
    d = Diagram("6-web")
    heading(d, "Many users, shared collections",
            "Everyone signs in with Google; every read or write passes one permission check")
    box(d, 100, 230, 320, 200, "Phone browser", ["Any phone, over", "HTTPS"], BLUE)
    box(d, 100, 600, 320, 200, "Command line", ["$--user me", "$--owner ana"], BLUE)

    box(d, 540, 200, 440, 300, "FastAPI web app",
        ["Collection & card pages", "Scan a photo", "Add a list or a whole set", "Decks: rules, cost, import", "Sharing and trading"], ACCENT)
    box(d, 540, 590, 440, 170, "Google sign-in", ["OAuth2 / OpenID Connect", "Cookie holds only user_id"], ORANGE)
    arrow(d, [(424, 330), (534, 330)])
    arrow(d, [(760, 504), (760, 584)], dashed=True)
    arrow(d, [(760, 586), (760, 506)], dashed=True)

    box(d, 1100, 220, 360, 420, "Permission check",
        ["$collection/db.py", "", "+can_view", "+can_edit", "", "Every read and write", "goes through here",
         "Not allowed → 403"], DANGER)
    arrow(d, [(984, 350), (1094, 350)])
    arrow(d, [(424, 700), (500, 700), (500, 830), (1280, 830), (1280, 646)])

    store(d, 1570, 230, 250, 240, "collection", ["users, cards, scans,", "shares, trades, decks"], GREEN)
    text(d, 1695, 500, "collection.db", 21, MUTED, anchor="middle")
    arrow(d, [(1464, 350), (1564, 350)])
    store(d, 1570, 560, 250, 240, "catalog", ["cards + prices", "read-only"], MUTED)
    text(d, 1695, 830, "catalog.db · prices.db", 21, MUTED, anchor="middle")

    footer(d, 910, "Sharing:  me → ana can VIEW  ·  me → ben can EDIT  ·  no share → the collection stays private")
    return d


def main() -> None:
    import cairosvg  # only needed here, so the project itself doesn't depend on it

    problems: list[str] = []
    for make in (overview, catalog, scan, identify, training, web):
        d = make()
        svg = d.svg()
        (OUT_DIR / f"{d.name}.svg").write_text(svg, encoding="utf-8")
        cairosvg.svg2png(bytestring=svg.encode(), write_to=str(OUT_DIR / f"{d.name}.png"))
        problems += d.overflows
        print(f"wrote {d.name}.svg and .png")
    for p in problems:
        print("TOO WIDE:", p)


if __name__ == "__main__":
    main()
