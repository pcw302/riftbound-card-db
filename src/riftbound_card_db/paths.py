"""Where the project's folders are, so commands work from any directory.

The paths are worked out from this file's own location (src/riftbound_card_db/paths.py),
not from the folder the command is run in. Running `uv run riftbound-card-db scan ...`
from your home folder then still finds data/ and models/ inside the project.
"""

from pathlib import Path

# This file is <project>/src/riftbound_card_db/paths.py, so the project folder is three levels up.
PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent

DATA_DIR = PROJECT_ROOT / "data"  # downloads, databases, images, index, scans (mostly gitignored)
MODELS_DIR = PROJECT_ROOT / "models"  # the trained card detector (committed)


class DataPaths:
    """Every file and folder inside a data folder, named once.

    The CLI makes one from --data-dir and the web app from its config, then passes it
    around instead of joining `data_dir / "catalog.db"` by hand in each command. Library
    functions keep taking plain Paths (they need one file, and tests pass temp files).
    """

    def __init__(self, root: Path) -> None:
        self.root = root
        # Databases
        self.catalog_db = root / "catalog.db"  # rebuilt by `update`
        self.collection_db = root / "collection.db"  # user data: never rebuilt
        self.backups = root / "backups"  # copies of collection.db made by `backup`
        self.prices_db = root / "prices.db"  # rebuilt by `prices`
        # Downloads, kept unchanged so builds can be repeated
        self.raw = root / "raw"
        self.raw_prices = root / "raw_prices"
        self.snapshot = root / "snapshot"  # committed offline copy of a raw download
        # Built from the catalog
        self.images = root / "images"
        self.thumbs = root / "thumbs"  # small copies of the images for the card grids (catalog/images.py)
        self.index = root / "index"
        # Scanning
        self.scans = root / "scans"  # photos of saved scans
        self.pending_scans = root / "pending_scans"  # web scans waiting for review
        self.uploads = root / "uploads"  # every photo sent to /scan, while KEEP_UPLOADS=true (web/uploads.py)
        self.upload_thumbs = root / "upload_thumbs"  # small JPEGs of uploads for the admin Users page
        self.pending_imports = root / "pending_imports"  # bulk-add lists waiting for review
        self.identify_result = root / "identify_result.jpg"
        # Benchmarks and training
        self.real_photos = root / "real_photos"
        self.benchmarks = root / "benchmarks"
        self.identifier_runs = root / "identifier_runs"
        self.benchmarks_real = root / "benchmarks" / "real"  # evaluate-real results (admin page)
        self.admin_jobs = root / "admin_jobs"  # logs of jobs started from the admin page
        self.figures = root / "figures"  # charts drawn for the admin page
        self.detector_dataset = root / "detector_dataset"
        self.detector_runs = root / "detector_runs"
        # Web app
        self.session_secret = root / "session_secret"
