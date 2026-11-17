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

import shutil
from dataclasses import dataclass
from pathlib import Path

from riftbound_card_db.admin import jobs
from riftbound_card_db.admin.stats import real_summary
from riftbound_card_db.errors import PipelineError
from riftbound_card_db.files import JsonObject, read_json_object, sha256_of
from riftbound_card_db.paths import MODELS_DIR, DataPaths
from riftbound_card_db.vision.index import HEAD_PATH

DETECTOR_PATH = MODELS_DIR / "card_detector.pt"  # the trained detector, committed to the repo


def install_head(new_head: Path) -> Path:
    """Copy a trained identification layer over the one the app uses."""
    HEAD_PATH.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(new_head, HEAD_PATH)
    return HEAD_PATH


def install_detector(new_weights: Path) -> Path:
    """Copy trained detector weights over the ones the app uses."""
    DETECTOR_PATH.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(new_weights, DETECTOR_PATH)
    return DETECTOR_PATH


@dataclass(frozen=True)
class Comparison:
    installed: JsonObject  # installed.json, as save_real_results wrote it
    candidate: JsonObject  # candidate.json
    rows: list[tuple[str, str, str]]  # (what, installed score, candidate score), e.g. ("Names right", "7/8", "8/8")
    no_loss: bool  # the candidate is at least as good on every row


def compare(job_dir: Path) -> Comparison | None:
    """The comparison a training job wrote, or None when either result file is missing
    (the job failed or was stopped before both evaluations ran)."""
    files = job_dir / "installed.json", job_dir / "candidate.json"
    if not all(f.is_file() for f in files):
        return None
    fix = f"Delete {job_dir} and run the training job again."
    installed, candidate = (read_json_object(f, ("models", "photos", "scans"), fix) for f in files)
    old, new = real_summary(files[0].name, installed), real_summary(files[1].name, candidate)
    # Raw counts are compared, not shares: both runs scored the same photos and scans, so
    # the totals are the same, and "7/8" is easier to check by hand than 87.5%.
    scores = [("Cards found", old.found, new.found, old.expected),
              ("Names right", old.right, new.right, old.labelled)]
    if old.scans and new.scans:  # only measured when there are confirmed scans
        scores.append(("Held-out scans right", int(old.scans["right"]), int(new.scans["right"]), int(old.scans["cards"])))
    rows = [(name, f"{a}/{total}", f"{b}/{total}") for name, a, b, total in scores]
    return Comparison(installed, candidate, rows, all(b >= a for _, a, b, _ in scores))


def newest_comparison(paths: DataPaths) -> tuple[jobs.Job, Comparison | None] | None:
    """The newest finished training job and its comparison, for the admin page."""
    for job in jobs.all_jobs(paths):
        if job.kind in jobs.TRAINED_MODEL and jobs.job_state(job) == "finished":
            return job, compare(jobs.job_dir(paths, job.id))
    return None


# The key in a result's "models" holding the scored file's sha256 (evaluate_real.save_real_results).
SHA_KEY: dict[jobs.Model, str] = {"identifier": "head_sha256", "detector": "detector_sha256"}


def count(score: str) -> int:
    """7 from "7/8" (a row of Comparison.rows)."""
    return int(score.split("/")[0])


INSTALL_FIX = "Run the training job again from the admin page; it ends by comparing the new model with the one in use."


def install_candidate(paths: DataPaths, job_id: str) -> jobs.Job:
    """Install the model a training job made, and return that job. Refuses
    (PipelineError) unless every check passes; models/ is untouched until then."""
    job = jobs.load_job(paths, job_id)  # NotFound for a bad or unknown id
    model = jobs.TRAINED_MODEL.get(job.kind)
    if model is None:
        raise PipelineError(f"Job {job.id} ({job.kind}) didn't train a model.", "Pick a finished training job.")
    if jobs.job_state(job) != "finished":
        raise PipelineError(f"Job {job.id} didn't finish ({jobs.job_state(job)}), so its model wasn't compared.", INSTALL_FIX)
    comparison = compare(jobs.job_dir(paths, job.id))
    if comparison is None:
        raise PipelineError(f"Job {job.id} has no comparison of the new model with the one in use.", INSTALL_FIX)
    if not comparison.no_loss:
        worse = ", ".join(name for name, old, new in comparison.rows if count(new) < count(old))
        raise PipelineError(
            f"The new model is worse than the one in use ({worse}).",
            "Keep the model in use. Add real photos or scans, or change the training, and train again.",
        )
    # The file must still be the one that was measured: training again after the comparison
    # replaces it, and those new weights have never been scored.
    candidate = jobs.candidate_file(model, paths)
    models = comparison.candidate.get("models")
    measured = models.get(SHA_KEY[model]) if isinstance(models, dict) else None
    if not candidate.is_file() or measured is None or sha256_of(candidate) != measured:
        raise PipelineError(f"The new model ({candidate}) changed since it was compared, or is missing.", INSTALL_FIX)
    if model == "identifier":
        install_head(candidate)
    else:
        install_detector(candidate)
    return job


def model_in_use(kind: str) -> Path:
    """The file in models/ that installing a job of this (training) kind replaces."""
    return HEAD_PATH if jobs.TRAINED_MODEL[kind] == "identifier" else DETECTOR_PATH
