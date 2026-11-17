"""The admin page (/admin): status and statistics for the people who run the app.

Only admins may open it (`AdminUser`; anyone else gets the same 404 as an unknown address).
Everything shown is read from files and databases; nothing is computed with the models,
so the page never imports torch. Later sections (Figures, Actions) are marked in the template.
"""

from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import Response

from riftbound_card_db.admin import stats
from riftbound_card_db.collection import db
from riftbound_card_db.files import JsonObject
from riftbound_card_db.paths import MODELS_DIR
from riftbound_card_db.vision.index import HEAD_PATH
from riftbound_card_db.web.deps import AdminUser, Database, State, page

router = APIRouter()

# The card detector's weights; vision/train_detector.py holds the same path, but importing it
# pulls in the training code, and this page must stay light.
DETECTOR_PATH = MODELS_DIR / "card_detector.pt"


def model_file(path: Path) -> tuple[str, str | None]:
    """(file name, when it was last changed, or None if the file is missing)."""
    if not path.is_file():
        return path.name, None
    return path.name, datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def newest(folder: Path, pattern: str) -> tuple[str, JsonObject] | None:
    found = stats.latest_json(folder, pattern)
    return None if found is None else (found[0].name, found[1])


@router.get("/admin")
def admin(request: Request, st: State, user: AdminUser, con: Database) -> Response:
    found_real = newest(st.paths.benchmarks_real, "*.json")
    real = None if found_real is None else stats.real_summary(*found_real)
    curve = stats.detector_curve(st.paths.detector_runs / "card_detector" / "results.csv")
    return page(
        request, "admin.html", user, active="admin",
        data=stats.data_status(st.paths),
        models=[model_file(HEAD_PATH), model_file(DETECTOR_PATH)],
        # Each of these is None when it has not been produced yet; the template then says
        # "Not run yet" and shows the command that makes it.
        scans=stats.scan_stats(db.scan_outcomes(con)),
        simulated=newest(st.paths.benchmarks, "*.json"),
        real=real,
        identifier=stats.latest_json(st.paths.identifier_runs / "seed0", "report.json"),
        detector_epochs=curve[-1] if curve else None,  # (last epoch, its mAP50-95)
    )
