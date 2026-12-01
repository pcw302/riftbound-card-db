"""The admin page (/admin): status, statistics and actions for the people who run the app.

Only admins may open it or use its forms (`AdminUser`; anyone else gets the same 404 as an
unknown address). Everything shown is read from files and databases; nothing is computed
with the models, so the page never imports torch.

Actions start a job (admin/jobs.py: a separate process, one at a time), stop it, or install
the model a training job made (admin/compare.py: only after a comparison shows no loss).
Every form posts and redirects (Post/Redirect/Get), so reloading never repeats an action.
Every POST also takes `SameOrigin` (web/deps.py), which refuses (403) a request another
site's page made the browser send. The SameSite=lax session cookie alone isn't enough: with
sign-in, such a POST arrives signed out (a 303 to /login), but in test mode (`--no-login`)
nobody signs in, so it would arrive as the test user, who may be an admin.

The POST routes are plain `def`, not `async def`: start_job and stop_job wait on file locks,
which would block every other request if run on the event loop. FastAPI runs plain `def`
routes on a worker thread.
"""

import sqlite3
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Form, Request
from fastapi.responses import FileResponse, RedirectResponse, Response

from riftbound_card_db.admin import compare, jobs, schema, stats, uploads
from riftbound_card_db.collection import db
from riftbound_card_db.admin.figures import FIGURES, SKIPPED_FILE
from riftbound_card_db.errors import NotFound, PipelineError
from riftbound_card_db.files import JsonObject, read_json_object
from riftbound_card_db.web.deps import AdminUser, Database, SameOrigin, State, User, page

router = APIRouter()


def model_file(path: Path) -> tuple[str, str | None]:
    """(file name, when it was last changed, or None if the file is missing)."""
    if not path.is_file():
        return path.name, None
    return path.name, datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def newest(folder: Path, pattern: str) -> tuple[str, JsonObject] | None:
    found = stats.latest_json(folder, pattern)
    return None if found is None else (found[0].name, found[1])


def figure_rows(st: State) -> list[tuple[str, str, bool, str | None]]:
    """(file, title, drawn, why not) per figure; the reasons are what `figures` last saved."""
    reasons: JsonObject = {}
    reasons_file = st.paths.figures / SKIPPED_FILE
    try:
        reasons = read_json_object(reasons_file, (), "Press Redraw figures.") if reasons_file.is_file() else {}
    except PipelineError:
        pass  # a damaged reasons file only loses the notes; Redraw figures rewrites it
    return [(name, title, (st.paths.figures / name).is_file(), reasons.get(name)) for name, title in FIGURES.items()]


def read_section[T](read: Callable[[], T], errors: dict[str, str], section: str) -> T | None:
    """read(), or None with the reason in errors[section] when its file is damaged. One bad
    result file then breaks only its own section, and Stop / Redraw figures stay usable."""
    try:
        return read()
    except PipelineError as e:
        errors[section] = f"{e.message} {e.fix}"
    except (KeyError, TypeError, ValueError, AttributeError) as e:  # valid JSON/CSV, wrong contents
        errors[section] = f"The newest result file is damaged ({e!r}). Run the command that made it again."
    return None


def read_real(st: State) -> stats.RealSummary | None:
    found = newest(st.paths.benchmarks_real, "*.json")
    return None if found is None else stats.real_summary(*found)


def update_since_start(st: State) -> bool:
    """Did an `update` job finish after this web app started? The scanner loaded the catalog,
    index and card names at start-up, so it doesn't know the new cards until a restart.
    (Reloading them from the page instead would mean noticing, on some page load, that a
    job in another process finished; a restart is simpler and says plainly what happens.)"""
    if st.scanner is None:
        return False  # scanning is off: nothing loaded, nothing to restart for
    for job in jobs.all_jobs(st.paths):
        if job.kind == "update" and jobs.job_state(job) == "finished" and job.finished_at:
            try:
                # finished_at is to the second (jobs.now), so compare whole seconds.
                return datetime.fromisoformat(job.finished_at) >= st.started_at.replace(microsecond=0)
            except ValueError:
                return False
    return False


def admin_page(
    request: Request, st: State, user: User, con: sqlite3.Connection, error: str | None = None, status_code: int = 200,
    installed: str | None = None, loaded: bool = False,
) -> Response:
    damaged: dict[str, str] = {}  # section -> why its file couldn't be read
    data = read_section(lambda: stats.data_status(st.paths), damaged, "data")
    simulated = read_section(lambda: newest(st.paths.benchmarks, "*.json"), damaged, "simulated")
    real = read_section(lambda: read_real(st), damaged, "real")
    identifier = read_section(lambda: stats.latest_json(st.paths.identifier_runs / "seed0", "report.json"),
                              damaged, "identifier")
    curve = read_section(lambda: stats.detector_curve(st.paths.detector_runs / "card_detector" / "results.csv"),
                         damaged, "detector")
    schema_graph = read_section(lambda: schema.schema_layout(st.paths), damaged, "schema")
    # The job shown under Actions: the running one, else the newest (to see how it ended).
    running = jobs.running_job(st.paths)
    shown = running or next(iter(jobs.latest_jobs(st.paths, 1)), None)
    # The newest training job's comparison; a damaged result file is shown there, not a 500.
    trained = compare.newest_training_job(st.paths)
    comparison, comparison_error = None, None
    if trained is not None:
        try:
            comparison = compare.compare(jobs.job_dir(st.paths, trained.id))
        except PipelineError as e:
            comparison_error = f"{e.message} {e.fix}"
    return page(
        request, "admin.html", user, status_code=status_code, active="admin", error=error,
        data=data,
        damaged=damaged,
        models=[model_file(compare.HEAD_PATH), model_file(compare.DETECTOR_PATH)],
        # Each of these is None when it has not been produced yet; the template then says
        # "Not run yet" and shows the command that makes it.
        scans=stats.scan_stats(db.scan_outcomes(con)),
        simulated=simulated,
        real=real,
        identifier=identifier,
        detector_epochs=curve[-1] if curve else None,  # (last epoch, its mAP50-95)
        figures=figure_rows(st),
        schema=schema_graph,
        job_kinds=jobs.JOB_KINDS,
        running=running,
        job=shown,
        job_label=None if shown is None else jobs.describe(shown),
        job_state=None if shown is None else jobs.job_state(shown),
        log=None if shown is None else jobs.read_log(st.paths, shown.id),
        trained=trained,
        restart_for_update=update_since_start(st),
        comparison=comparison,
        comparison_error=comparison_error,
        # Only for a usable no-loss comparison: whether Install is offered, or why not.
        install_state=compare.install_state(trained, comparison) if trained and comparison and comparison.no_loss else None,
        # After an install: the file to commit (only for a real training kind, never echoed as typed).
        installed_file=compare.model_in_use(installed).name if installed in jobs.TRAINED_MODEL else None,
        loaded=loaded,  # the web app's models were reloaded with it
    )


@router.get("/admin")
def admin(request: Request, st: State, user: AdminUser, con: Database, installed: str | None = None,
          loaded: bool = False) -> Response:
    return admin_page(request, st, user, con, installed=installed, loaded=loaded)


UPLOADS_SHOWN = 120  # newest uploads on the Users page; older ones stay on disk and in backups


@router.get("/admin/users")
def admin_users(request: Request, st: State, user: AdminUser, con: Database, uploader: int | None = None) -> Response:
    """Who uses the app, and the photos kept from them (KEEP_UPLOADS=true). Read-only: it
    changes nothing, so it's safe to open while the site is in use. uploader: a user id, to
    show only that user's uploads."""
    people = db.user_summaries(con)
    names = {p.id: p.name for p in people}
    kept = uploads.list_uploads(st.paths.uploads)
    per_user: dict[int, int] = {}
    last_upload: dict[int, str] = {}
    for u in kept:  # newest first, so the first one seen per user is their latest
        if u.user_id is not None:
            per_user[u.user_id] = per_user.get(u.user_id, 0) + 1
            last_upload.setdefault(u.user_id, u.uploaded_at)
    shown = [u for u in kept if uploader is None or u.user_id == uploader]
    saved = db.saved_photo_files(con)
    return page(
        request, "admin_users.html", user, active="admin",
        people=people, names=names, per_user=per_user, last_upload=last_upload,
        uploads=[(u, u.saved(saved)) for u in shown[:UPLOADS_SHOWN]], total=len(shown), all_total=len(kept),
        uploader=uploader if uploader in names else None,
        failed=sum(1 for u in kept if u.error is not None),
        keep_uploads=st.config.keep_uploads,
    )


@router.get("/admin/uploads/{folder}/photo")
def admin_upload_photo(folder: str, st: State, user: AdminUser) -> Response:
    """The photo as it was uploaded (admins only, like the page: these are people's photos)."""
    return FileResponse(uploads.upload_photo(st.paths.uploads, folder))


@router.get("/admin/uploads/{folder}/thumb.jpg")
def admin_upload_thumb(folder: str, st: State, user: AdminUser) -> Response:
    return FileResponse(uploads.thumbnail(st.paths.uploads, st.paths.upload_thumbs, folder), media_type="image/jpeg")


@router.post("/admin/jobs", dependencies=[SameOrigin])
def start_job(request: Request, st: State, user: AdminUser, con: Database, kind: Annotated[str, Form()]) -> Response:
    # Only the data paths, the kind (start_job refuses one not in JOB_KINDS) and the admin's
    # name go to start_job: no form value ever reaches the command it runs.
    try:
        jobs.start_job(st.paths, kind, user.name)
    except PipelineError as e:
        return admin_page(request, st, user, con, error=f"{e.message} {e.fix}", status_code=400)
    return RedirectResponse("/admin", status_code=303)


@router.post("/admin/jobs/stop", dependencies=[SameOrigin])
def stop_job(request: Request, st: State, user: AdminUser, con: Database) -> Response:
    try:
        jobs.stop_job(st.paths)
    except PipelineError as e:
        return admin_page(request, st, user, con, error=f"{e.message} {e.fix}", status_code=400)
    return RedirectResponse("/admin", status_code=303)


@router.post("/admin/install", dependencies=[SameOrigin])
def install(request: Request, st: State, user: AdminUser, con: Database, job_id: Annotated[str, Form()]) -> Response:
    try:
        job = compare.install_candidate(st.paths, job_id)  # every check, then the copy
    except PipelineError as e:  # including NotFound for an unknown job: shown on the page, 400
        return admin_page(request, st, user, con, error=f"{e.message} {e.fix}", status_code=400)
    if st.scanner is None:  # no models loaded (scanning off): they load the new file at start-up
        return RedirectResponse(f"/admin?installed={job.kind}", status_code=303)
    try:
        st.scanner.reload()  # the web app's loaded models: swap in the new file now
    except Exception as e:  # any failure: the file is installed either way, so say so honestly
        detail = f"{e.message} {e.fix}" if isinstance(e, PipelineError) else repr(e)
        return admin_page(
            request, st, user, con, installed=job.kind, status_code=500,
            error=f"The new model was installed, but the app could not load it ({detail}). Restart the web app.",
        )
    return RedirectResponse(f"/admin?installed={job.kind}&loaded=1", status_code=303)


@router.get("/admin/figures/{name}")
def figure(st: State, user: AdminUser, name: str) -> Response:
    # Admin-only (not under /static): figures can show scan statistics. Only the names in
    # FIGURES are served, so the address can never point at another file.
    if name not in FIGURES:
        raise NotFound(f"There is no figure {name!r}.", "Pick one from the Figures list on the admin page.")
    path = st.paths.figures / name
    if not path.is_file():
        raise NotFound(f"{name} has not been drawn yet.", "Press Redraw figures on the admin page.")
    return FileResponse(path, media_type="image/png")
