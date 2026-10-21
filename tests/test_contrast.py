"""The web app's colours stay readable: WCAG AA asks for 4.5:1 contrast for normal text.
Reads web/static/tokens.css, so changing a colour there re-runs the check."""

import re
from pathlib import Path

import pytest

TOKENS = Path(__file__).parents[1] / "src" / "riftbound_card_db" / "web" / "static" / "tokens.css"
AA = 4.5


def colours() -> dict[str, str]:
    """{'bg': '#0f1117', ...}: every `--name: #rrggbb;` in tokens.css."""
    return dict(re.findall(r"--([\w-]+):\s*(#[0-9a-fA-F]{6})\b", TOKENS.read_text()))


def luminance(colour: str) -> float:
    """WCAG relative luminance (0 = black, 1 = white)."""
    channels = [int(colour[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def mix(top: str, bottom: str, share: float) -> str:
    """CSS color-mix(in srgb, top share%, bottom): used for tinted badges and chips."""
    return "#" + "".join(
        f"{round(int(top[i:i + 2], 16) * share + int(bottom[i:i + 2], 16) * (1 - share)):02x}" for i in (1, 3, 5)
    )


def contrast(a: str, b: str) -> float:
    light, dark = sorted([luminance(a), luminance(b)], reverse=True)
    return (light + 0.05) / (dark + 0.05)


C = colours()
DOMAINS = ["fury", "calm", "mind", "body", "chaos", "order", "colorless"]

# (what, text colour, background), for every text-on-colour pair the pages use.
PAIRS = [
    *[(f"{text} on {surface}", C[text], C[surface])
      for text in ("text", "text-muted") for surface in ("bg", "surface-1", "surface-2")],
    ("links on the page", C["accent"], C["bg"]),
    ("button text on the accent", C["accent-ink"], C["accent"]),
    ("Remove button", C["danger"], C["surface-1"]),
    ("amber warning text", C["warning"], C["surface-1"]),
    ("Foil mark on a tile", C["order"], "#0a0c12"),  # web.css .tile .foil, on rgba(10, 12, 18, .85)
    # Badges: coloured text on a 14% tint of the same colour (app.css .badge)
    *[(f"{name} badge", C[name], mix(C[name], C["surface-1"], 0.14)) for name in ("success", "warning", "mind")],
    ("Edit badge", C["accent-hover"], mix(C["accent"], C["surface-1"], 0.18)),
    # A ticked domain chip: --text on a 16% tint of the domain colour
    *[(f"{d} chip", C["text"], mix(C[d], C["surface-1"], 0.16)) for d in DOMAINS],
]


@pytest.mark.parametrize(("what", "text", "background"), PAIRS, ids=[p[0] for p in PAIRS])
def test_text_is_readable(what: str, text: str, background: str) -> None:
    assert contrast(text, background) >= AA, f"{what}: {contrast(text, background):.2f}:1 is below {AA}:1"
