"""Runs one admin job: `python -m riftbound_card_db.admin.runner <job folder>`.

Started by admin/jobs.py::start_job as its own process (and process group). It runs the
steps in the folder's plan.json one after another, each as a separate CLI process, with
their output appended to log.txt, and keeps job.json up to date: `step` as each starts,
then `exit_code` and `finished_at` last. The first step that fails ends the job.

Stop (SIGTERM) ends the current step and records exit code 143 (128 + 15, the usual code
for "ended by SIGTERM").
"""

import os
import signal
import subprocess
import sys
import traceback
from pathlib import Path
from types import FrameType

from riftbound_card_db.admin.jobs import now, update_job
from riftbound_card_db.errors import PipelineError
from riftbound_card_db.files import read_json_object

STOPPED = 143


class Stopped(Exception):
    """Raised by the SIGTERM handler, wherever the runner happens to be."""


def on_sigterm(signum: int, frame: FrameType | None) -> None:
    raise Stopped


def main(job_folder: Path) -> int:
    # Handle Stop first, so as little as possible runs before the runner can record it.
    signal.signal(signal.SIGTERM, on_sigterm)
    # Lower priority (nice 10), inherited by every step: a scan on the web server gets the
    # CPU first. Done here rather than in Popen's preexec_fn, which isn't safe in a program
    # with threads (the web server runs requests on a thread pool).
    os.nice(10)
    # Failed until a step's own exit code says otherwise: whatever goes wrong in the runner
    # itself (a missing program, a full disk, a damaged plan.json) must never look "finished".
    exit_code = 1
    try:
        update_job(job_folder, pid=os.getpid())
        plan = read_json_object(
            job_folder / "plan.json", ("cli", "data_dir", "steps"), "Start the job again from the admin page."
        )
        with open(job_folder / "log.txt", "a", encoding="utf-8") as log:
            for number, step in enumerate(plan["steps"], start=1):
                update_job(job_folder, step=number)
                log.write(f"$ riftbound-card-db {' '.join(step)}\n")
                log.flush()  # before the step's own output, which goes straight to the file
                # subprocess.run kills the step if Stopped is raised while it waits.
                code = subprocess.run(
                    [*plan["cli"], "--data-dir", plan["data_dir"], *step],
                    stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                ).returncode
                if code != 0:
                    exit_code = code
                    break
            else:  # every step succeeded (or there were none)
                exit_code = 0
    except Stopped:
        # The step got the same SIGTERM (it is in our process group); run() has killed and waited for it.
        exit_code = STOPPED
        print("Stopped.", flush=True)
    except PipelineError as e:
        exit_code = 1
        print(f"ERROR: {e}", flush=True)
    except Exception:  # a bug or a system error: keep the traceback in the log (stdout is log.txt)
        exit_code = 1
        traceback.print_exc(file=sys.stdout)
        sys.stdout.flush()
    finally:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)  # a second Stop must not interrupt the last write
        update_job(job_folder, exit_code=exit_code, finished_at=now())
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main(Path(sys.argv[1])))
