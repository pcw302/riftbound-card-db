"""Candidate models: compare a newly trained model with the one in use, and install it.

A training job (admin/jobs.py) ends by running `evaluate-real` twice into its folder:
`installed.json` (the model in use) and `candidate.json` (the new one), on the same real
photos and held-out scans. `compare` reads those two files; nothing here runs a model.

The install gate (`install_candidate`) copies a candidate into models/ only when the job
finished, the comparison shows no loss, and the candidate file is still the one measured.

The installers live here rather than in vision/train_*.py because those modules import
PyTorch / Ultralytics at the top, and the admin page must stay light. The vision modules
re-export them, so the CLI's `--install` copies to the same place.
"""

import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from riftbound_card_db.admin import jobs
from riftbound_card_db.admin.stats import real_summary
from riftbound_card_db.errors import PipelineError
from riftbound_card_db.files import JsonObject, read_json_object, sha256_of
from riftbound_card_db.paths import MODELS_DIR, DataPaths
from riftbound_card_db.vision.index import HEAD_PATH

DETECTOR_PATH = MODELS_DIR / "card_detector.pt"  # the trained detector, committed to the repo

# The key in a result's "models" holding the scored file's sha256 (evaluate_real.models_used).
SHA_KEY: dict[jobs.Model, str] = {"identifier": "head_sha256", "detector": "detector_sha256"}


def install_file(source: Path, destination: Path, expected_sha256: str | None = None) -> Path:
    """Copy source over destination atomically: first to a temporary file next to it (same
    folder, so os.replace is one atomic rename), then swapped in. The app never sees half a
    file. With expected_sha256, the copy itself is hashed before the swap, so the bytes
    installed are exactly the bytes that were measured even if training rewrites the source."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(destination.name + ".installing")
    shutil.copyfile(source, temporary)
    if expected_sha256 is not None and sha256_of(temporary) != expected_sha256:
        temporary.unlink()
        raise PipelineError(f"The new model ({source}) changed since it was compared.", INSTALL_FIX)
    os.replace(temporary, destination)
    return destination


def install_head(new_head: Path, expected_sha256: str | None = None) -> Path:
    """Make new_head the identification layer the app uses (models/identify_head.npy)."""
    return install_file(new_head, HEAD_PATH, expected_sha256)


def install_detector(new_weights: Path, expected_sha256: str | None = None) -> Path:
    """Make new_weights the detector the app uses (models/card_detector.pt)."""
    return install_file(new_weights, DETECTOR_PATH, expected_sha256)


def models_in_use() -> dict[jobs.Model, Path]:
    # A function, not a constant, so tests that point HEAD_PATH/DETECTOR_PATH elsewhere are followed.
    return {"identifier": HEAD_PATH, "detector": DETECTOR_PATH}


@dataclass(frozen=True)
class Row:
    name: str  # "Cards found", "Names right", "Held-out scans right"
    installed: int  # the model in use's score...
    installed_total: int  # ...out of this many
    candidate: int
    candidate_total: int
    lower_is_better: bool = False  # False finds: fewer is better


@dataclass(frozen=True)
class Comparison:
    installed: JsonObject  # installed.json, as save_real_results wrote it
    candidate: JsonObject  # candidate.json
    rows: list[Row]
    problem: str | None  # why the two runs can't be compared, or None

    @property
    def no_loss(self) -> bool:
        """The candidate is at least as good on every row, measured on the same things."""
        return self.problem is None and not self.worse()

    def worse(self) -> list[str]:
        return [r.name for r in self.rows
                if (r.candidate > r.installed if r.lower_is_better else r.candidate < r.installed)]


DIFFERENT_RUNS = "The two runs measured different photos or scans."
NOTHING_MEASURED = "Nothing was measured: add labelled photos to data/real_photos/ or confirm some scans."


def compare(job_dir: Path) -> Comparison | None:
    """The comparison a training job wrote, or None when either result file is missing
    (the job failed or was stopped before both evaluations ran). A damaged file is a
    PipelineError."""
    files = job_dir / "installed.json", job_dir / "candidate.json"
    if not all(f.is_file() for f in files):
        return None
    fix = f"Delete {job_dir} and run the training job again."
    installed, candidate = (read_json_object(f, ("models", "photos", "scans"), fix) for f in files)
    try:
        old, new = real_summary(files[0].name, installed), real_summary(files[1].name, candidate)
        # Raw counts, not shares: "7/8" is easier to check by hand than 87.5%.
        # False finds are out of the same card count, so a different photo set shows as different totals.
        rows = [Row("Cards found", old.found, old.expected, new.found, new.expected),
                Row("False finds", old.false_finds, old.expected, new.false_finds, new.expected, lower_is_better=True),
                Row("Names right", old.right, old.labelled, new.right, new.labelled)]
        if old.scans and new.scans:  # only measured when there are confirmed scans
            rows.append(Row("Held-out scans right", int(old.scans["right"]), int(old.scans["cards"]),
                            int(new.scans["right"]), int(new.scans["cards"])))
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        raise PipelineError(f"A result file in {job_dir} is not an evaluate-real result ({e!r}).", fix) from e
    # Counts only compare when both runs scored the same photos and scans. A scan confirmed
    # between the two runs, say, changes the totals and could hide a loss.
    same = all(r.installed_total == r.candidate_total for r in rows) and bool(old.scans) == bool(new.scans)
    if not same:
        return Comparison(installed, candidate, rows, DIFFERENT_RUNS)
    # Every row 0/0 (no labelled photos, no held-out scans) would pass "no worse" without
    # measuring anything, so it is not a usable comparison.
    if all(r.installed_total == 0 and r.candidate_total == 0 for r in rows):
        return Comparison(installed, candidate, rows, NOTHING_MEASURED)
    return Comparison(installed, candidate, rows, None)


def newest_training_job(paths: DataPaths, include_running: bool = False) -> jobs.Job | None:
    """The newest finished training job: the one whose comparison the admin page shows.
    With include_running, a running one counts too: the `figures` step at the end of a
    training job runs while that job is still "running", and must draw its own comparison,
    never an older job's."""
    states = ("finished", "running") if include_running else ("finished",)
    return next((job for job in jobs.all_jobs(paths)
                 if job.kind in jobs.TRAINED_MODEL and jobs.job_state(job) in states), None)


INSTALL_FIX = "Run the training job again from the admin page; it ends by comparing the new model with the one in use."


def check_models_in_use(comparison: Comparison) -> None:
    """The "installed" run must have measured the files in models/ now. Otherwise (a git pull
    of a newer model, a CLI --install, or installing the other model since) the candidate was
    only shown to beat a model that is no longer in use."""
    measured = comparison.installed.get("models")
    if not isinstance(measured, dict):
        raise PipelineError("The comparison does not say which models it measured.", INSTALL_FIX)
    for model, path in models_in_use().items():
        # No sha256 recorded means no file then ("none" / "classic"), so there must be none now.
        now = sha256_of(path) if path.is_file() else None
        if measured.get(SHA_KEY[model]) != now:
            raise PipelineError("The model in use changed since this comparison.",
                                "Train again so the comparison measures the model in use.")


InstallState = Literal["ready", "installed", "stale"]


def install_state(job: jobs.Job, comparison: Comparison) -> InstallState:
    """For the page: may this (no-loss) candidate be offered for install? "installed" when its
    model is already the one in use (installed since the comparison), "stale" when the models
    in use changed in any other way (check_models_in_use would refuse), else "ready"."""
    try:
        check_models_in_use(comparison)
        return "ready"
    except PipelineError:
        model = jobs.TRAINED_MODEL[job.kind]
        path = models_in_use()[model]
        models = comparison.candidate.get("models")
        measured = models.get(SHA_KEY[model]) if isinstance(models, dict) else None
        if isinstance(measured, str) and path.is_file() and sha256_of(path) == measured:
            return "installed"
        return "stale"


def install_candidate(paths: DataPaths, job_id: str) -> jobs.Job:
    """Install the model a training job made, and return that job. Refuses
    (PipelineError) unless every check passes; models/ is untouched until then."""
    job = jobs.load_job(paths, job_id)  # NotFound for a bad or unknown id
    model = jobs.TRAINED_MODEL.get(job.kind)
    if model is None:
        raise PipelineError(f"Job {job.id} ({job.kind}) didn't train a model.", "Pick a finished training job.")
    # start.lock: no job can start while this runs (a training job rewrites the candidate file).
    with jobs.locked_start(paths):
        running = jobs.running_job(paths)
        if running is not None:
            raise PipelineError(f"A job is running: {jobs.describe(running)}.", "Install when it has finished.")
        if jobs.job_state(job) != "finished":
            raise PipelineError(f"Job {job.id} didn't finish ({jobs.job_state(job)}), so its model wasn't compared.", INSTALL_FIX)
        comparison = compare(jobs.job_dir(paths, job.id))
        if comparison is None:
            raise PipelineError(f"Job {job.id} has no comparison of the new model with the one in use.", INSTALL_FIX)
        if comparison.problem is not None:
            raise PipelineError(comparison.problem, "Train again.")
        if not comparison.no_loss:
            raise PipelineError(
                f"The new model is worse than the one in use ({', '.join(comparison.worse())}).",
                "Keep the model in use. Add real photos or scans, or change the training, and train again.",
            )
        check_models_in_use(comparison)
        # The file installed must be the one measured: training again after the comparison
        # replaces it, and those new weights have never been scored. Checked here, and again
        # by install_file on its own copy, so nothing can change the bytes before the swap.
        candidate = jobs.candidate_file(model, paths)
        models = comparison.candidate.get("models")
        measured = models.get(SHA_KEY[model]) if isinstance(models, dict) else None
        if not candidate.is_file() or not isinstance(measured, str) or sha256_of(candidate) != measured:
            raise PipelineError(f"The new model ({candidate}) changed since it was compared, or is missing.", INSTALL_FIX)
        if model == "identifier":
            install_head(candidate, measured)
        else:
            install_detector(candidate, measured)
    return job


def model_in_use(kind: str) -> Path:
    """The file in models/ that installing a job of this (training) kind replaces."""
    return models_in_use()[jobs.TRAINED_MODEL[kind]]
