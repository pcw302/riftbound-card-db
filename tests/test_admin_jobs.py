"""Admin jobs: CLI steps run by a separate runner process, one job at a time.

These tests start real child processes (the runner, then `python -m riftbound_card_db.cli`
for each step), but only with cheap steps: `--help`, an unknown command, or a fake
command that sleeps. Nothing touches the network or a model.
"""

import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from riftbound_card_db.admin import jobs
from riftbound_card_db.admin.jobs import JOB_KINDS, Job, JobKind
from riftbound_card_db.errors import NotFound, PipelineError
from riftbound_card_db.paths import DataPaths

# A stand-in for the CLI that just sleeps, so a job stays running while the test looks at it.
SLEEPER = [sys.executable, "-c", "import time; time.sleep(30)"]


def kind(*steps: list[str]) -> JobKind:
    return JobKind(label="Test job", minutes="1", steps=lambda paths, job_folder: [list(s) for s in steps])


def wait_until_done(paths: DataPaths, job_id: str) -> Job:
    """Poll the job until it isn't running any more (at most 10 s)."""
    for _ in range(200):
        job = jobs.load_job(paths, job_id)
        if jobs.job_state(job) != "running":
            return job
        time.sleep(0.05)
    raise AssertionError(f"job {job_id} still running after 10 s")


@pytest.fixture
def paths(tmp_path: Path) -> Iterator[DataPaths]:
    data = DataPaths(tmp_path)
    yield data
    # Never leave a runner behind: stop whatever is still running and wait for it.
    running = jobs.running_job(data)
    if running is not None:
        jobs.stop_job(data)
        wait_until_done(data, running.id)


def test_job_runs_and_records_exit_code(paths: DataPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(JOB_KINDS, "test", kind(["--help"], ["--help"]))
    job = jobs.start_job(paths, "test", "alice", python=[sys.executable])
    assert job.started_by == "alice"
    assert job.pid is not None

    done = wait_until_done(paths, job.id)
    assert jobs.job_state(done) == "finished"
    assert done.exit_code == 0
    assert done.step == 2
    assert done.finished_at is not None
    log = jobs.read_log(paths, job.id)
    assert "$ riftbound-card-db --help" in log
    assert "Riftbound card scanner and collection." in log  # the CLI's help text
    assert jobs.running_job(paths) is None


def test_failing_step_stops_the_job(paths: DataPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(JOB_KINDS, "test", kind(["no-such-command"], ["--help"]))
    job = jobs.start_job(paths, "test", "alice", python=[sys.executable])

    done = wait_until_done(paths, job.id)
    assert jobs.job_state(done) == "failed"
    assert done.exit_code == 2  # argparse's code for a bad command line
    assert done.step == 1
    log = jobs.read_log(paths, job.id)
    assert "invalid choice" in log
    assert "$ riftbound-card-db --help" not in log  # step 2 never ran


def test_second_job_is_refused(paths: DataPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(JOB_KINDS, "test", kind(["sleep"]))
    first = jobs.start_job(paths, "test", "alice", python=[sys.executable], cli=SLEEPER)
    assert jobs.job_state(first) == "running"
    assert jobs.running_job(paths) == jobs.load_job(paths, first.id)

    with pytest.raises(PipelineError, match="A job is already running: Test job, started by alice") as e:
        jobs.start_job(paths, "test", "bob", python=[sys.executable])
    assert "stop it" in e.value.fix
    assert [j.id for j in jobs.latest_jobs(paths)] == [first.id]  # no folder made for the refused one


def test_dead_runner_shows_stopped(paths: DataPaths) -> None:
    folder = paths.admin_jobs / "20261117T101500Z"
    folder.mkdir(parents=True)
    # Linux pids never go above 2**22, so this one can't be alive.
    job = Job("20261117T101500Z", "update", "alice", "2026-11-17T10:15:00+00:00", 2**22 + 1, None, None, 1)
    jobs.write_job(folder, job)

    assert jobs.job_state(jobs.load_job(paths, job.id)) == "stopped"
    assert jobs.running_job(paths) is None


def test_killed_runner_is_reaped_and_shows_stopped(paths: DataPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    """A runner killed outright writes no exit code. The web server started it, so unless
    the server waits for it, it stays a zombie whose pid still looks alive."""
    monkeypatch.setitem(JOB_KINDS, "test", kind(["sleep"]))
    job = jobs.start_job(paths, "test", "alice", python=[sys.executable], cli=SLEEPER)
    assert job.pid is not None
    os.killpg(job.pid, signal.SIGKILL)

    done = wait_until_done(paths, job.id)
    assert jobs.job_state(done) == "stopped"
    assert done.exit_code is None


def test_stop_job(paths: DataPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(JOB_KINDS, "test", kind(["sleep"], ["--help"]))
    job = jobs.start_job(paths, "test", "alice", python=[sys.executable], cli=SLEEPER)
    for _ in range(200):  # wait (at most 10 s) until the runner has started its first step
        if jobs.load_job(paths, job.id).step == 1:
            break
        time.sleep(0.05)
    jobs.stop_job(paths)

    done = wait_until_done(paths, job.id)
    assert jobs.job_state(done) == "failed"
    assert done.exit_code == 143
    assert done.finished_at is not None
    assert done.step == 1  # step 2 never started


def test_stop_job_with_nothing_running_does_nothing(paths: DataPaths) -> None:
    jobs.stop_job(paths)


def test_unknown_kind_is_refused(paths: DataPaths) -> None:
    with pytest.raises(PipelineError, match="Unknown job kind 'bake-a-cake'"):
        jobs.start_job(paths, "bake-a-cake", "alice")
    assert not paths.admin_jobs.exists() or not any(paths.admin_jobs.iterdir())


def test_job_ids_are_checked(paths: DataPaths) -> None:
    for bad in ["../../etc", "20261117T101500Z/../x", "", "latest"]:
        with pytest.raises(NotFound):
            jobs.read_log(paths, bad)
    with pytest.raises(NotFound):
        jobs.read_log(paths, "20261117T101500Z")  # well-formed but no such job


def test_two_jobs_in_one_second_get_different_ids(paths: DataPaths) -> None:
    names = [jobs.new_job_folder(paths, "20261117T101500Z").name for _ in range(3)]
    assert names == ["20261117T101500Z", "20261117T101500Z-2", "20261117T101500Z-3"]


def test_latest_jobs_newest_first(paths: DataPaths) -> None:
    for job_id in ["20261101T000000Z", "20261117T000000Z", "20261117T000000Z-2", "20261105T000000Z"]:
        folder = paths.admin_jobs / job_id
        folder.mkdir(parents=True)
        jobs.write_job(folder, Job(job_id, "figures", "alice", "2026-11-01T00:00:00+00:00", None, "x", 0, 1))
    assert [j.id for j in jobs.latest_jobs(paths, n=3)] == [
        "20261117T000000Z-2", "20261117T000000Z", "20261105T000000Z",
    ]


def test_read_log_returns_the_last_lines(paths: DataPaths) -> None:
    folder = paths.admin_jobs / "20261117T101500Z"
    folder.mkdir(parents=True)
    (folder / "log.txt").write_text("".join(f"line {i}\n" for i in range(5000)), encoding="utf-8")
    assert jobs.read_log(paths, "20261117T101500Z", lines=3) == "line 4997\nline 4998\nline 4999"


def test_compare_steps_score_installed_then_candidate(paths: DataPaths) -> None:
    folder = paths.admin_jobs / "20261117T101500Z"
    steps = JOB_KINDS["train-detector"].steps(paths, folder)
    candidate = paths.detector_runs / "card_detector" / "weights" / "best.pt"
    assert steps == [
        ["train-detector"],
        ["evaluate-real", "--out", str(folder / "installed.json")],
        ["evaluate-real", "--detector-weights", str(candidate), "--out", str(folder / "candidate.json")],
        ["figures"],
    ]
    scans = JOB_KINDS["train-identifier-scans"].steps(paths, folder)
    assert scans[0] == ["train-identifier", "--with-scans"]
    head = paths.identifier_runs / "seed0" / "identify_head.npy"
    assert scans[2] == ["evaluate-real", "--head", str(head), "--out", str(folder / "candidate.json")]


def test_job_json_is_plain(paths: DataPaths) -> None:
    folder = paths.admin_jobs / "20261117T101500Z"
    folder.mkdir(parents=True)
    job = Job("20261117T101500Z", "update", "alice", "2026-11-17T10:15:00+00:00", 12, None, None, 0)
    jobs.write_job(folder, job)
    assert json.loads((folder / "job.json").read_text(encoding="utf-8"))["started_by"] == "alice"
    assert jobs.load_job(paths, job.id) == job


def test_runner_that_cannot_run_a_step_fails(paths: DataPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    """An unexpected error in the runner (here: the step's program doesn't exist) is a
    failed job with the traceback in the log, never "finished"."""
    monkeypatch.setitem(JOB_KINDS, "test", kind(["--help"]))
    job = jobs.start_job(paths, "test", "alice", python=[sys.executable], cli=["/no/such/python"])

    done = wait_until_done(paths, job.id)
    assert jobs.job_state(done) == "failed"
    assert done.exit_code == 1
    assert "FileNotFoundError" in jobs.read_log(paths, job.id)


def write_unfinished_job(paths: DataPaths, pid: int) -> Job:
    folder = paths.admin_jobs / "20261117T101500Z"
    folder.mkdir(parents=True)
    job = Job("20261117T101500Z", "update", "alice", "2026-11-17T10:15:00+00:00", pid, None, None, 1)
    jobs.write_job(folder, job)
    return job


def test_reused_pid_is_not_the_runner(paths: DataPaths) -> None:
    """After a reboot the job's old pid may belong to another program. That program is
    alive, but it isn't this job's runner: the job is stopped, and Stop leaves it alone."""
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)
    try:
        job = write_unfinished_job(paths, other.pid)
        assert jobs.job_state(job) == "stopped"
        assert jobs.running_job(paths) is None
        jobs.stop_job(paths)
        assert other.poll() is None  # still running: no signal was sent
    finally:
        other.kill()
        other.wait()


def test_stop_refused_by_the_system_is_explained(paths: DataPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    job = write_unfinished_job(paths, 2**22 + 1)
    monkeypatch.setattr(jobs, "running_job", lambda p: job)  # pretend it's another user's live runner

    def refuse(pid: int, signum: int) -> None:
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(jobs.os, "killpg", refuse)
    with pytest.raises(PipelineError, match="not allowed to stop") as e:
        jobs.stop_job(paths)
    assert "same user" in e.value.fix


def test_stop_is_written_to_the_log(paths: DataPaths, monkeypatch: pytest.MonkeyPatch) -> None:
    """Stop writes a line to the log first, so even a runner stopped before it could set up
    (and write its own exit code) shows why it ended."""
    monkeypatch.setitem(JOB_KINDS, "test", kind(["sleep"]))
    job = jobs.start_job(paths, "test", "alice", python=[sys.executable], cli=SLEEPER)
    jobs.stop_job(paths)  # straight away, probably before the runner's handler exists
    done = wait_until_done(paths, job.id)
    assert jobs.job_state(done) in ("failed", "stopped")
    assert "Stop requested" in jobs.read_log(paths, job.id)


def test_unreadable_job_shows_as_failed_without_blocking_others(
    paths: DataPaths, monkeypatch: pytest.MonkeyPatch,
) -> None:
    broken = paths.admin_jobs / "20261101T000000Z"
    broken.mkdir(parents=True)
    (broken / "job.json").write_text("{not json", encoding="utf-8")

    [shown] = jobs.latest_jobs(paths)
    assert shown.id == "20261101T000000Z"
    assert jobs.job_state(shown) == "failed"
    assert jobs.running_job(paths) is None

    monkeypatch.setitem(JOB_KINDS, "test", kind(["--help"]))
    job = jobs.start_job(paths, "test", "alice", python=[sys.executable])
    assert jobs.job_state(wait_until_done(paths, job.id)) == "finished"


def test_job_id_with_a_trailing_newline_is_refused(paths: DataPaths) -> None:
    # `$` in a regex also matches just before a final newline; the whole id must match.
    with pytest.raises(NotFound):
        jobs.job_dir(paths, "20261117T101500Z\n")
