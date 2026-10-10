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
