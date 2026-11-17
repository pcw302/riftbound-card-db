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
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

from riftbound_card_db.admin import compare, jobs, stats
from riftbound_card_db.collection import db
from riftbound_card_db.errors import PipelineError
from riftbound_card_db.files import read_json_object
from riftbound_card_db.paths import DataPaths

FIGURES: dict[str, str] = {
    "benchmark-history.png": "Simulated benchmark over time",
    "confirm-threshold.png": "Confirmation threshold",
    "scans-by-week.png": "Scans by week",
    "identifier-before-after.png": "Identification layer, before and after",
    "detector-training.png": "Card detector training",
    "candidate-vs-installed.png": "New model vs the one in use",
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


def run_label(file_name: str) -> str:
    """"20261101T093000Z-seed2.json" -> "11-01 09:30 s2": two runs on one day still differ."""
    match = re.match(r"\d{4}(\d\d)(\d\d)T(\d\d)(\d\d)\d\dZ-seed(\d+)", file_name)
    if match is None:
        return file_name[:12]
    month, day, hour, minute, seed = match.groups()
    return f"{month}-{day} {hour}:{minute} s{seed}"


def benchmark_history(paths: DataPaths, con: sqlite3.Connection, colours: dict[str, str]) -> Any:
    files = sorted(paths.benchmarks.glob("*.json")) if paths.benchmarks.is_dir() else []
    if not files:
        raise Skip("no benchmark run yet")
    fix = "Delete the file and run `uv run riftbound-card-db evaluate` again."
    runs = [(run_label(f.name), read_json_object(f, ("single_cards",), fix)["single_cards"]) for f in files]
    fig, ax = new_figure(colours, FIGURES["benchmark-history.png"])
    x = list(range(len(runs)))
    for key, label, colour in (("top1", "top-1", "accent"), ("top3", "top-3", "success"), ("same_name_top1", "same name top-1", "warning")):
        ax.plot(x, [r[key] for _, r in runs], marker="o", label=label, color=colours[colour])
    ax.set_xticks(x, [stamp for stamp, _ in runs], rotation=30, ha="right")
    ax.set_ylim(0, 1.02)
    label_axes(ax, colours, "run (date)", "share of photos")
    style_legend(ax, colours)
    return fig


def confirm_threshold(paths: DataPaths, con: sqlite3.Connection, colours: dict[str, str]) -> Any:
    found = stats.latest_json(paths.benchmarks, "*.json")
    if found is None:
        raise Skip("no benchmark run yet")
    single = found[1].get("single_cards") or {}
    table = single.get("threshold_table")
    if not table:
        raise Skip(f"{found[0].name} has no threshold table; run `uv run riftbound-card-db evaluate` again")
    fig, ax = new_figure(colours, FIGURES["confirm-threshold.png"])
    ax.plot([row[0] for row in table], [row[2] for row in table], marker="o", color=colours["success"],
            label="wrong answers asked about (want high)")
    ax.plot([row[0] for row in table], [row[1] for row in table], marker="o", color=colours["danger"],
            label="right answers asked about (want low)")
    in_use = single.get("confirm_below")
    if in_use is not None:
        ax.axvline(in_use, color=colours["accent"], linestyle="--", label=f"in use: {in_use:.2f}")
    ax.set_ylim(0, 1.02)
    label_axes(ax, colours, "ask the person to confirm below this similarity", "share of cards")
    style_legend(ax, colours)
    return fig


def scans_by_week(paths: DataPaths, con: sqlite3.Connection, colours: dict[str, str]) -> Any:
    summary = stats.scan_stats(db.scan_outcomes(con))
    if summary is None:
        raise Skip("no scans yet")
    weeks = [w for w, _, _ in summary.by_week]
    fig, ax = new_figure(colours, FIGURES["scans-by-week.png"])
    ax.bar(weeks, [c for _, c, _ in summary.by_week], color=colours["accent"], label="cards scanned")
    label_axes(ax, colours, "ISO week", "cards scanned")
    right = ax.twinx()
    right.plot(weeks, [s for _, _, s in summary.by_week], marker="o", color=colours["success"], label="first guess kept")
    right.set_ylim(0, 1.02)
    right.set_ylabel("first guess kept", color=colours["text-muted"])
    right.tick_params(colors=colours["text-muted"])
    for spine in right.spines.values():
        spine.set_color(colours["border"])
    handles = ax.get_legend_handles_labels()[0] + right.get_legend_handles_labels()[0]
    legend = ax.legend(handles=handles, facecolor=colours["bg"], edgecolor=colours["border"])
    for text in legend.get_texts():
        text.set_color(colours["text"])
    return fig


def identifier_before_after(paths: DataPaths, con: sqlite3.Connection, colours: dict[str, str]) -> Any:
    found = stats.latest_json(paths.identifier_runs / "seed0", "report.json")
    if found is None:
        raise Skip("identification layer not trained yet; run `uv run riftbound-card-db train-identifier`")
    report = found[1]
    groups = [("trained cards", "trained_cards"), ("held-out cards", "held_out"), ("held-out, tough photos", "held_out_tough")]
    try:
        before = [float(report[f"{key}_before"]) for _, key in groups]
        after = [float(report[f"{key}_after"]) for _, key in groups]
    except (KeyError, TypeError, ValueError) as e:
        raise Skip(f"{found[0]} is not a training report ({e!r}); run `uv run riftbound-card-db train-identifier`") from e
    fig, ax = new_figure(colours, FIGURES["identifier-before-after.png"])
    x = list(range(len(groups)))
    width = 0.38
    ax.bar([i - width / 2 for i in x], before, width, color=colours["text-muted"], label="plain CLIP")
    ax.bar([i + width / 2 for i in x], after, width, color=colours["accent"], label="with layer")
    ax.set_xticks(x, [label for label, _ in groups])
    ax.set_ylim(0, 1.02)
    label_axes(ax, colours, "", "top-1 accuracy (simulated photos)")
    style_legend(ax, colours)
    return fig


def detector_training(paths: DataPaths, con: sqlite3.Connection, colours: dict[str, str]) -> Any:
    curve = stats.detector_curve(paths.detector_runs / "card_detector" / "results.csv")
    if curve is None:
        raise Skip("detector not trained yet; run `uv run riftbound-card-db train-detector`")
    fig, ax = new_figure(colours, FIGURES["detector-training.png"])
    ax.plot([e for e, _ in curve], [m for _, m in curve], color=colours["accent"], marker="o", markersize=3)
    label_axes(ax, colours, "epoch", "mAP50-95")
    return fig


def candidate_vs_installed(paths: DataPaths, con: sqlite3.Connection, colours: dict[str, str]) -> Any:
    # A running job counts: this figure is drawn by the last step of a training job, while
    # that job is still running. Its own comparison is drawn, or nothing; never an older job's.
    trained = compare.newest_training_job(paths, include_running=True)
    if trained is None:
        raise Skip("no finished training job yet; start one from the admin page")
    try:
        comparison = compare.compare(jobs.job_dir(paths, trained.id))
    except PipelineError as e:
        raise Skip(f"the comparison of job {trained.id} is damaged ({e.message} {e.fix})") from e
    if comparison is None:
        if jobs.job_state(trained) == "running":
            raise Skip(f"job {trained.id} is still training")
        raise Skip(f"job {trained.id} has no comparison (its evaluation steps did not both run)")
    fig, ax = new_figure(colours, f"{FIGURES['candidate-vs-installed.png']} (job {trained.id})")
    x = list(range(len(comparison.rows)))
    width = 0.38
    # Shares, so rows with different totals sit on one axis; the counts are labelled on the bars.
    for offset, label, colour, right, total in (
        (-width / 2, "in use", "text-muted", [r.installed for r in comparison.rows], [r.installed_total for r in comparison.rows]),
        (width / 2, "new", "accent", [r.candidate for r in comparison.rows], [r.candidate_total for r in comparison.rows]),
    ):
        bars = ax.bar([i + offset for i in x], [a / b if b else 0.0 for a, b in zip(right, total)], width,
                      color=colours[colour], label=label)
        ax.bar_label(bars, labels=[f"{a}/{b}" for a, b in zip(right, total)], color=colours["text"])
    ax.set_xticks(x, [r.name for r in comparison.rows])
    ax.set_ylim(0, 1.1)
    label_axes(ax, colours, "", "share right")
    style_legend(ax, colours)
    return fig


DRAWERS: dict[str, Callable[[DataPaths, sqlite3.Connection, dict[str, str]], Any]] = {
    "benchmark-history.png": benchmark_history,
    "confirm-threshold.png": confirm_threshold,
    "scans-by-week.png": scans_by_week,
    "identifier-before-after.png": identifier_before_after,
    "detector-training.png": detector_training,
    "candidate-vs-installed.png": candidate_vs_installed,
}


SKIPPED_FILE = "skipped.json"  # name -> reason for the figures not drawn, so the admin page can say why


def make_figures(paths: DataPaths, con: sqlite3.Connection) -> dict[str, str | None]:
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
            save_png(draw(paths, con, colours), paths.figures / name, colours)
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
    reasons = {name: reason for name, reason in results.items() if reason}
    temporary = paths.figures / (SKIPPED_FILE + ".tmp")
    temporary.write_text(json.dumps(reasons, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(temporary, paths.figures / SKIPPED_FILE)
    return results
