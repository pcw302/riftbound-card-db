"""Admin jobs: long CLI commands (update, training, benchmarks) started from the admin page.

A job runs in its own process, `python -m riftbound_card_db.admin.runner <job folder>`,
which runs each step as `riftbound-card-db --data-dir <root> <step...>` (runner.py). The
web server only starts it, reads its files and can stop it, so a 2-hour training never
slows a scan and survives page reloads.

A job is a folder `data/admin_jobs/<id>/` (like pending scans, so it survives restarts):
- `job.json`: the `Job` below, rewritten whole (atomically) whenever it changes;
- `plan.json`: what the runner should run (the CLI command, the data folder, the steps);
- `log.txt`: everything the steps print.

Only one job runs at a time: training and benchmarks each want every CPU core.
"""

import fcntl
import json
import os
import re
import signal
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from riftbound_card_db.errors import NotFound, PipelineError
from riftbound_card_db.files import read_json_object
from riftbound_card_db.paths import DataPaths

# A job id is the UTC time it started, plus "-2", "-3"... when two start in the same second.
# Ids come back from web forms, so they are checked against this before touching any file.
JOB_ID = re.compile(r"\d{8}T\d{6}Z(-\d+)?")  # always used with fullmatch: `$` would allow a final newline

JOB_FIX = "Pick a job from the list on the admin page."

# How a step is run when no test says otherwise: this project's CLI, by the same Python.
DEFAULT_CLI = [sys.executable, "-m", "riftbound_card_db.cli"]


@dataclass(frozen=True)
class JobKind:
    label: str  # shown on the button and in the job list
    minutes: str  # expected time, shown on the button ("~2 h")
    # The CLI argument lists to run, given the data paths and the job's folder.
    steps: Callable[[DataPaths, Path], list[list[str]]]


Model = Literal["identifier", "detector"]


def candidate_file(model: Model, paths: DataPaths) -> Path:
    """Where training leaves a new model (the "candidate"); it is only used once installed."""
    if model == "identifier":
        return paths.identifier_runs / "seed0" / "identify_head.npy"
    return paths.detector_runs / "card_detector" / "weights" / "best.pt"


def compare(model: Model, paths: DataPaths, job_folder: Path) -> list[list[str]]:
    """After training: score the installed model, then the new candidate, on the same real
    photos and held-out scans. The admin page shows Install only if the candidate is no worse."""
    option = "--head" if model == "identifier" else "--detector-weights"
    return [
        ["evaluate-real", "--out", str(job_folder / "installed.json")],
        ["evaluate-real", option, str(candidate_file(model, paths)), "--out", str(job_folder / "candidate.json")],
    ]


# Every job the admin page can start. Each is a fixed list of CLI arguments: nothing typed
# into a form is ever passed to a command.
JOB_KINDS: dict[str, JobKind] = {
    "update": JobKind("Update the catalog", "~10 min", lambda p, f: [["update"], ["figures"]]),
    "evaluate": JobKind("Simulated benchmark", "~2 min", lambda p, f: [["evaluate"], ["figures"]]),
    "evaluate-real": JobKind("Real-photo benchmark", "~1 min", lambda p, f: [["evaluate-real"], ["figures"]]),
    "train-identifier": JobKind(
        "Retrain identification", "~10 min",
        lambda p, f: [["train-identifier"], *compare("identifier", p, f), ["figures"]],
    ),
    "train-identifier-scans": JobKind(
        "Retrain identification with scans", "~10 min",
        lambda p, f: [["train-identifier", "--with-scans"], *compare("identifier", p, f), ["figures"]],
    ),
    "train-detector": JobKind(
        "Retrain the card detector", "~2 h",
        lambda p, f: [["train-detector"], *compare("detector", p, f), ["figures"]],
    ),
    "check-sets": JobKind("Check for new sets", "~1 min", lambda p, f: [["check-sets"]]),
    "figures": JobKind("Redraw the figures", "~1 min", lambda p, f: [["figures"]]),
}

# The jobs that train a model, and which model: they end with a comparison (see compare above).
TRAINED_MODEL: dict[str, Model] = {
    "train-identifier": "identifier", "train-identifier-scans": "identifier", "train-detector": "detector",
}


@dataclass(frozen=True)
class Job:
    id: str
    kind: str
    started_by: str  # user name
    started_at: str  # ISO time, UTC
    pid: int | None  # the runner's process id (also its process group)
    finished_at: str | None
    exit_code: int | None  # None while running; 143 when stopped
    step: int  # how many steps have started (1-based number of the current step)


JobState = Literal["running", "finished", "failed", "stopped"]


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def job_dir(paths: DataPaths, job_id: str) -> Path:
    """The folder of a job, after checking the id can't point anywhere else (`../`)."""
    if not JOB_ID.fullmatch(job_id):
        raise NotFound(f"There is no job {job_id!r}.", JOB_FIX)
    return paths.admin_jobs / job_id


def new_job_folder(paths: DataPaths, stamp: str) -> Path:
    """Make the folder of a new job named `stamp`, or `stamp-2`, `stamp-3`... if taken.
    mkdir without exist_ok is the check, so two jobs can never share a folder."""
    paths.admin_jobs.mkdir(parents=True, exist_ok=True)
    number = 1
    while True:
        folder = paths.admin_jobs / (stamp if number == 1 else f"{stamp}-{number}")
        try:
            folder.mkdir()
            return folder
        except FileExistsError:
            number += 1


def write_job(folder: Path, job: Job) -> None:
    """Write job.json whole, through a temporary file: the web server and the runner both
    read it, and os.replace means a reader sees the old file or the new one, never half."""
    temporary = folder / "job.json.tmp"
    temporary.write_text(json.dumps(asdict(job), indent=2), encoding="utf-8")
    os.replace(temporary, folder / "job.json")


def read_job(folder: Path) -> Job:
    data = read_json_object(
        folder / "job.json", tuple(Job.__dataclass_fields__),
        f"Delete the folder {folder} if the job is no longer needed.",
    )
    return Job(**{name: data[name] for name in Job.__dataclass_fields__})


def load_job(paths: DataPaths, job_id: str) -> Job:
    folder = job_dir(paths, job_id)
    if not (folder / "job.json").is_file():
        raise NotFound(f"There is no job {job_id!r}.", JOB_FIX)
    return read_job(folder)


@contextmanager
def locked(lock_file: Path) -> Iterator[None]:
    """Hold an exclusive lock on lock_file (waiting for it). Both the web server and the
    runner change job.json; the lock stops one's read-change-write from undoing the other's."""
    with open(lock_file, "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def locked_start(paths: DataPaths) -> AbstractContextManager[None]:
    paths.admin_jobs.mkdir(parents=True, exist_ok=True)
    return locked(paths.admin_jobs / "start.lock")


def update_job(folder: Path, **changes: Any) -> Job:
    """Change some fields of job.json, under the job's lock."""
    with locked(folder / "job.lock"):
        job = replace(read_job(folder), **changes)
        write_job(folder, job)
    return job


RUNNER_MODULE = "riftbound_card_db.admin.runner"


def is_this_jobs_runner(job: Job) -> bool:
    """Is job.pid alive and really this job's runner?

    os.kill(pid, 0) alone isn't enough: after a reboot (or a WSL restart) during a job, its
    old pid can belong to any other program, and the job would look "running" forever,
    block every new job, and Stop would signal a stranger. So the process's command line
    (/proc/<pid>/cmdline, Linux) must be `... -m riftbound_card_db.admin.runner <this job's
    folder>`. A zombie has an empty command line, so it counts as dead too.
    """
    if job.pid is None:
        return False
    try:
        arguments = Path(f"/proc/{job.pid}/cmdline").read_bytes().decode(errors="replace").split("\0")
    except OSError:  # no such process, or not ours to look at
        return False
    return RUNNER_MODULE in arguments and any(Path(a).name == job.id for a in arguments)


def job_state(job: Job) -> JobState:
    if job.exit_code is not None:
        return "finished" if job.exit_code == 0 else "failed"
    # No exit code: the runner is still going, or died without writing one (server
    # restarted, machine rebooted, killed outright, stopped before it was ready).
    if job.pid == os.getpid():  # this server is starting it right now (start_job holds start.lock)
        return "running"
    return "running" if is_this_jobs_runner(job) else "stopped"


def all_jobs(paths: DataPaths) -> list[Job]:
    """Every job, newest first."""
    if not paths.admin_jobs.is_dir():
        return []

    def order(folder: Path) -> tuple[str, int]:  # "...Z-10" after "...Z-9", unlike plain text
        stamp, _, number = folder.name.partition("-")
        return stamp, int(number or 1)

    folders = [f for f in paths.admin_jobs.iterdir() if JOB_ID.fullmatch(f.name) and (f / "job.json").is_file()]
    return [read_job_or_broken(f) for f in sorted(folders, key=order, reverse=True)]


def read_job_or_broken(folder: Path) -> Job:
    """read_job, except that a damaged job.json gives a failed job of kind "unreadable"
    instead of an error: one bad folder must not hide the other jobs or block new ones.
    (write_job replaces the file whole, so this only happens if something else damaged it.)"""
    try:
        return read_job(folder)
    except (PipelineError, TypeError):  # TypeError: a field of the wrong type
        return Job(folder.name, "unreadable", "?", "", None, None, 1, 0)


def latest_jobs(paths: DataPaths, n: int = 10) -> list[Job]:
    """The newest n jobs, newest first."""
    return all_jobs(paths)[:n]


def running_job(paths: DataPaths) -> Job | None:
    """The job running now, if any. Every job is checked, not just the newest, in case an
    older one is somehow still going."""
    return next((job for job in all_jobs(paths) if job_state(job) == "running"), None)


def describe(job: Job) -> str:
    kind = JOB_KINDS.get(job.kind)
    when = job.started_at.replace("T", " ")[:16] + " UTC"
    return f"{kind.label if kind else job.kind}, started by {job.started_by} at {when}"


def wait_in_background(process: subprocess.Popen[bytes]) -> None:
    """Wait for the runner on a daemon thread, so it is reaped when it ends.

    The web server is the runner's parent. A child that ends is kept as a "zombie" until
    its parent waits for it, and os.kill(pid, 0) still finds a zombie, so a runner killed
    outright would look "running" forever. A thread blocked in wait() costs nothing and
    is simpler than a double fork. (After a server restart the runner's new parent is
    init, which reaps it.)"""
    threading.Thread(target=process.wait, name=f"job-{process.pid}", daemon=True).start()


def start_job(
    paths: DataPaths, kind: str, started_by: str, python: list[str] | None = None, cli: list[str] | None = None,
) -> Job:
    """Start a job of this kind in the background and return it.

    `python` runs the runner and `cli` runs each step (default: this project's CLI). Tests
    pass a `cli` that only sleeps, to have a job that stays running.
    """
    if kind not in JOB_KINDS:
        raise PipelineError(f"Unknown job kind {kind!r}.", f"Use one of: {', '.join(JOB_KINDS)}.")
    # The lock makes "check nothing runs, then start" one step, in case two admins click at
    # once. It is held until the runner's pid is in job.json (see stop_job).
    with locked_start(paths):
        running = running_job(paths)
        if running is not None:
            raise PipelineError(f"A job is already running: {describe(running)}.", "Wait for it to finish, or stop it.")
        folder = new_job_folder(paths, datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ"))
        plan = {"cli": cli or DEFAULT_CLI, "data_dir": str(paths.root), "steps": JOB_KINDS[kind].steps(paths, folder)}
        (folder / "plan.json").write_text(json.dumps(plan, indent=2), encoding="utf-8")
        # Until the runner's pid is known, the job carries this server's pid: job_state calls
        # that "running", and if this server dies right now the job shows "stopped".
        job = Job(folder.name, kind, started_by, now(), os.getpid(), None, None, 0)
        write_job(folder, job)
        try:
            with open(folder / "log.txt", "ab") as log:
                process = subprocess.Popen(
                    [*(python or [sys.executable]), "-m", "riftbound_card_db.admin.runner", str(folder)],
                    stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, close_fds=True,
                    # Its own process group, so Stop can signal the runner and its step together,
                    # and Ctrl+C on the web server doesn't kill the job.
                    start_new_session=True,
                    env={**os.environ, "PYTHONUNBUFFERED": "1"},  # log lines appear as they are printed
                )
        except OSError as e:
            update_job(folder, exit_code=1, finished_at=now())
            raise PipelineError(f"Could not start the job: {e}", "Check that Python and the project are installed.") from e
        wait_in_background(process)
        return update_job(folder, pid=process.pid)


def stop_job(paths: DataPaths) -> None:
    """Ask the running job to stop (SIGTERM to its process group). The runner then ends its
    step and records exit code 143. Does nothing if no job is running (a second click)."""
    # start.lock: a job being started is finished starting (its runner's pid is in job.json)
    # before we look, so Stop never misses a job that has just been started.
    with locked_start(paths):
        job = running_job(paths)
        if job is None or job.pid is None:
            return
        # Written first, so the log says why the job ended even if the runner is stopped
        # before it could set up and record exit code 143 itself (its state is then "stopped").
        with open(job_dir(paths, job.id) / "log.txt", "a", encoding="utf-8") as log:
            log.write(f"Stop requested at {now()}.\n")
        try:
            os.killpg(job.pid, signal.SIGTERM)
        except ProcessLookupError:  # it ended in the meantime
            pass
        except PermissionError as e:
            raise PipelineError(
                f"The system is not allowed to stop the job ({e}).",
                "Run the web app as the same user that started the job, or stop it with `kill` in a terminal.",
            ) from e


def read_log(paths: DataPaths, job_id: str, lines: int = 200) -> str:
    """The last `lines` lines of a job's log. Only the end of the file is read: a training
    log can grow to megabytes, and the page shows just the tail."""
    folder = job_dir(paths, job_id)
    if not folder.is_dir():
        raise NotFound(f"There is no job {job_id!r}.", JOB_FIX)
    log = folder / "log.txt"
    if not log.is_file():
        return ""
    with open(log, "rb") as handle:
        size = handle.seek(0, os.SEEK_END)
        handle.seek(max(0, size - lines * 400))  # generous: log lines are rarely over 400 bytes
        tail = handle.read().decode("utf-8", errors="replace")
    return "\n".join(tail.splitlines()[-lines:])
