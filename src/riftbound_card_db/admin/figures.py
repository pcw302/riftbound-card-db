"""Validation figures for the admin page, drawn from results already saved on disk.

Nothing here runs a model: each figure reads a result file (or the scan outcomes) and is
skipped, with a reason, when there is nothing to draw. The page never imports this module
(matplotlib is heavy); only the `figures` command does, and the page serves the PNGs.

Reproducible: the same inputs give the same bytes. Fixed size and dpi, the Agg backend, no
"Software" metadata (which would name the matplotlib version), no dates drawn from the clock.
Colours come from the web app's tokens.css, so the figures match the app and the slides.
"""

import json
import os
import re
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from riftbound_card_db.admin import compare, jobs, stats
from riftbound_card_db.errors import PipelineError
from riftbound_card_db.files import read_json_object
from riftbound_card_db.paths import DataPaths

# Two figures, chosen for what they tell the admin (decided with the user, 2026-11-17):
# is the app getting better over time, and is the newly trained model better than the one in use.
FIGURES: dict[str, str] = {
    "accuracy-over-time.png": "Accuracy over time",
    "new-vs-in-use.png": "New model vs the one in use",
}

TOKENS_CSS = Path(__file__).resolve().parent.parent / "web" / "static" / "tokens.css"
SIZE, DPI = (8, 4.5), 150  # fixed, so the same data always gives the same picture


def read_colours(css: Path = TOKENS_CSS) -> dict[str, str]:
    """The `--name: #hex;` custom properties of tokens.css, by name without the dashes."""
    found = dict(re.findall(r"--([\w-]+):\s*(#[0-9a-fA-F]{6})\s*;", css.read_text(encoding="utf-8")))
    needed = ("bg", "surface-1", "border", "text", "text-muted", "accent", "success", "danger", "warning")
    missing = [name for name in needed if name not in found]
    if missing:
        raise PipelineError(f"{css} has no colour {', '.join(missing)}.", "Restore the file from git (tokens.css).")
    return found


class Skip(Exception):
    """Raised by a drawing function when there is nothing to draw; the text is the reason."""


def new_figure(colours: dict[str, str], title: str) -> tuple[Any, Any]:
    from matplotlib import pyplot as plt  # heavy import, only when drawing

    fig, ax = plt.subplots(figsize=SIZE, dpi=DPI, facecolor=colours["bg"])
    ax.set_facecolor(colours["surface-1"])
    ax.set_title(title, color=colours["text"], loc="left")
    ax.tick_params(colors=colours["text-muted"])
    ax.grid(color=colours["border"], linewidth=0.6)
    ax.set_axisbelow(True)
    for spine in ax.spines.values():
        spine.set_color(colours["border"])
    return fig, ax


def style_legend(ax: Any, colours: dict[str, str]) -> None:
    legend = ax.legend(facecolor=colours["bg"], edgecolor=colours["border"])
    for text in legend.get_texts():
        text.set_color(colours["text"])


def label_axes(ax: Any, colours: dict[str, str], x: str, y: str) -> None:
    ax.set_xlabel(x, color=colours["text-muted"])
    ax.set_ylabel(y, color=colours["text-muted"])


def save_png(fig: Any, destination: Path, colours: dict[str, str]) -> None:
    """Write to a .tmp file, then swap it in, so a reader never sees half a picture."""
    from matplotlib import pyplot as plt

    fig.tight_layout()
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(destination.name + ".tmp")
    try:
        fig.savefig(temporary, format="png", facecolor=colours["bg"], metadata={"Software": None})
    finally:
        plt.close(fig)
    os.replace(temporary, destination)


STAMP = re.compile(r"(\d{8}T\d{6}Z)")  # result files are named by the UTC time of the run


def run_time(file: Path) -> datetime:
    """When a saved result was made, from its name ("20261101T093000Z-seed2.json")."""
    match = STAMP.match(file.name)
    if match is None:
        raise PipelineError(f"{file} isn't named like a saved result (UTC time first).",
                            f"Move it out of {file.parent}.")
    return datetime.strptime(match.group(1), "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)


def json_files(folder: Path) -> list[Path]:
    return sorted(folder.glob("*.json")) if folder.is_dir() else []


def accuracy_over_time(paths: DataPaths, colours: dict[str, str]) -> Any:
    """Every saved evaluation of the models in use, on one time axis: real photos (the number
    that matters most, with its count so a small test set is visible), held-out scans, and the
    simulated benchmark for comparison. A dotted line marks each time the models in use changed."""
    real_files, simulated_files = json_files(paths.benchmarks_real), json_files(paths.benchmarks)
    if not real_files and not simulated_files:
        raise Skip("no evaluation run yet; press Evaluate real photos (or run `uv run riftbound-card-db evaluate-real`)")
    fix = "Delete the file and run the evaluation again."
    real = [(run_time(f), read_json_object(f, ("photos",), fix)) for f in real_files]
    simulated = [(run_time(f), read_json_object(f, ("single_cards",), fix)["single_cards"]) for f in simulated_files]

    fig, ax = new_figure(colours, FIGURES["accuracy-over-time.png"])
    named = [(when, stats.real_summary(f"{when:%Y%m%d}", data)) for when, data in real]
    named = [(when, s) for when, s in named if s.labelled]
    if named:
        ax.plot([w for w, _ in named], [s.right / s.labelled for _, s in named], marker="o", linewidth=2,
                color=colours["accent"], label="real photos: names right")
        for when, s in named:
            ax.annotate(f"{s.right}/{s.labelled}", (when, s.right / s.labelled), textcoords="offset points",
                        xytext=(0, 8), ha="center", fontsize=8, color=colours["text"])
    scans = [(when, data["scans"]) for when, data in real if data.get("scans") and data["scans"].get("cards")]
    if scans:
        ax.plot([w for w, _ in scans], [s["right"] / s["cards"] for _, s in scans], marker="s",
                color=colours["success"], label="held-out scans: right")
    if simulated:
        ax.plot([w for w, _ in simulated], [s["top1"] for _, s in simulated], marker="^", linestyle="--",
                color=colours["text-muted"], label="simulated photos: top-1")
    # Where the models in use changed between two real-photo runs (a new install, or a git pull).
    previous = None
    for when, data in real:
        models = data.get("models") or {}
        used = (models.get("head_sha256"), models.get("detector_sha256"))
        if previous is not None and used != previous:
            ax.axvline(when, color=colours["warning"], linestyle=":", linewidth=1)
            ax.annotate("models changed", (when, 0.02), rotation=90, fontsize=7, color=colours["warning"],
                        textcoords="offset points", xytext=(-3, 0), ha="right", va="bottom")
        previous = used
    import matplotlib.dates as mdates

    # At least a few days either side, so one run (or runs on one day) doesn't stretch the axis over years.
    times = [w for w, _ in real] + [w for w, _ in simulated]
    first, last = min(times) - timedelta(days=2), max(times) + timedelta(days=2)
    ax.set_xlim(first, last)
    ax.xaxis.set_major_locator(mdates.DayLocator(interval=max(1, (last - first).days // 7)))  # about 7 ticks
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%b %d"))
    ax.set_ylim(0, 1.1)
    ax.yaxis.set_major_formatter(lambda y, _: f"{y:.0%}")
    label_axes(ax, colours, "date of the evaluation (UTC)", "right")
    style_legend(ax, colours)
    return fig


def verdict(comparison: compare.Comparison) -> tuple[str, str]:
    """The comparison's outcome in words, and the colour to write it in."""
    if comparison.problem:
        return f"Not comparable: {comparison.problem}", "warning"
    worse = comparison.worse()
    if worse:
        return f"Worse on {', '.join(worse).lower()}: not installable", "danger"
    return "No loss on any row: can be installed", "success"


def new_vs_in_use(paths: DataPaths, colours: dict[str, str]) -> Any:
    """The newest training job's comparison: one pair of bars per measure, with the counts,
    the difference, and the verdict that decides whether Install is offered."""
    # A running job counts: this figure is drawn by the last step of a training job, while
    # that job is still running. Its own comparison is drawn, or nothing; never an older job's.
    trained = compare.newest_training_job(paths, include_running=True)
    if trained is None:
        raise Skip("no training job yet; press one of the Retrain buttons")
    try:
        comparison = compare.compare(jobs.job_dir(paths, trained.id))
    except PipelineError as e:
        raise Skip(f"the comparison of job {trained.id} is damaged ({e.message} {e.fix})") from e
    if comparison is None:
        if jobs.job_state(trained) == "running":
            raise Skip(f"job {trained.id} is still training")
        raise Skip(f"job {trained.id} has no comparison (its evaluation steps did not both run)")

    fig, ax = new_figure(colours, f"{FIGURES['new-vs-in-use.png']} (job {trained.id})")
    rows = comparison.rows
    y = list(range(len(rows)))[::-1]  # first row at the top
    height = 0.38
    # Shares, so rows with different totals sit on one axis; the counts are written on the bars.
    for offset, label, colour, right, total in (
        (height / 2, "in use", "text-muted", [r.installed for r in rows], [r.installed_total for r in rows]),
        (-height / 2, "new", "accent", [r.candidate for r in rows], [r.candidate_total for r in rows]),
    ):
        bars = ax.barh([i + offset for i in y], [a / b if b else 0.0 for a, b in zip(right, total)], height,
                       color=colours[colour], label=label)
        ax.bar_label(bars, labels=[f" {a}" if r.lower_is_better else f" {a}/{b}" for r, a, b in zip(rows, right, total)],
                     color=colours["text"], fontsize=8)
    ax.set_yticks(y, [f"{r.name}{' (fewer is better)' if r.lower_is_better else ''}  ({r.candidate - r.installed:+d})"
                      for r in rows])
    # Shares stay at or below 100% (found is capped at the cards there), but keep room for the labels.
    shares = [r.installed / r.installed_total for r in rows if r.installed_total] + \
        [r.candidate / r.candidate_total for r in rows if r.candidate_total]
    ax.set_xlim(0, max([1.0, *shares]) + 0.15)
    ax.xaxis.set_major_formatter(lambda x, _: f"{x:.0%}")
    text, colour = verdict(comparison)
    ax.text(0, 1.02, text, transform=ax.transAxes, color=colours[colour], fontsize=10, fontweight="bold", va="bottom")
    ax.set_title(ax.get_title(loc="left"), loc="left", color=colours["text"], pad=22)
    label_axes(ax, colours, "share right (same photos and scans for both)", "")
    style_legend(ax, colours)
    return fig


DRAWERS: dict[str, Callable[[DataPaths, dict[str, str]], Any]] = {
    "accuracy-over-time.png": accuracy_over_time,
    "new-vs-in-use.png": new_vs_in_use,
}


SKIPPED_FILE = "skipped.json"  # name -> reason for the figures not drawn, so the admin page can say why


def make_figures(paths: DataPaths) -> dict[str, str | None]:
    """Draw every figure that has data. Per figure: None when written, else why it was skipped.
    A skipped figure's old picture is removed, so the page never shows a picture that no
    longer matches the results. A damaged input file skips only its own figure (with the
    reason), never the others. The reasons are also saved in skipped.json for the page."""
    import matplotlib

    matplotlib.use("Agg")  # no window: draw straight to files
    from matplotlib import pyplot as plt

    colours = read_colours()
    results: dict[str, str | None] = {}
    for name, draw in DRAWERS.items():
        try:
            save_png(draw(paths, colours), paths.figures / name, colours)
            results[name] = None
            continue
        except Skip as skip:
            results[name] = str(skip)
        except PipelineError as e:
            results[name] = f"an input file is damaged: {e.message} {e.fix}"
        except (KeyError, TypeError, ValueError, IndexError, AttributeError) as e:
            results[name] = f"an input file is damaged ({e!r}); run the command that made it again"
        plt.close("all")  # a drawer that failed half way must not leak its figure
        (paths.figures / name).unlink(missing_ok=True)
    paths.figures.mkdir(parents=True, exist_ok=True)
    for old in paths.figures.glob("*.png"):  # pictures from figures that no longer exist
        if old.name not in FIGURES:
            old.unlink()
    reasons = {name: reason for name, reason in results.items() if reason}
    temporary = paths.figures / (SKIPPED_FILE + ".tmp")
    temporary.write_text(json.dumps(reasons, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(temporary, paths.figures / SKIPPED_FILE)
    return results
