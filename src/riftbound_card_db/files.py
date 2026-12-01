"""Small helpers for the JSON and checksum files the pipeline reads and writes."""

import hashlib
import json
import shutil
from pathlib import Path
from typing import Any

from riftbound_card_db.errors import PipelineError

# A JSON object after json.loads(): string keys, values of any JSON type.
JsonObject = dict[str, Any]


def sha256_of(path: Path) -> str:
    """Fingerprint of a file's bytes: any change to the file changes this value."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_json_object(path: Path, required_keys: tuple[str, ...], fix: str) -> JsonObject:
    """Read a JSON file that must be an object containing required_keys.

    A missing file, invalid JSON, or the wrong shape all raise a PipelineError
    with the given fix, instead of a KeyError traceback further down.
    """
    if not path.is_file():
        raise PipelineError(f"{path} does not exist.", fix)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise PipelineError(f"{path} is not valid JSON: {e}", fix) from e
    if not isinstance(data, dict):
        raise PipelineError(f"{path} should contain a JSON object, not {type(data).__name__}.", fix)
    missing = [key for key in required_keys if key not in data]
    if missing:
        raise PipelineError(f"{path} is missing the key(s): {', '.join(missing)}.", fix)
    return data


def copy_new_files(source: Path, destination: Path) -> int:
    """Copy every file under `source` that `destination` lacks, keeping the folder layout;
    returns how many were copied. For folders whose files never change once written
    (scan photos named by their sha256, upload folders), so a file that already exists is
    the same file and is skipped: each backup only copies what is new.

    A missing `source` copies nothing. Unfinished `.tmp` files are skipped. Each copy is
    written to a `.tmp` file and then renamed, so an interrupted backup never leaves half a
    photo under its real name (which the next backup would then skip)."""
    if not source.is_dir():
        return 0
    copied = 0
    for file in sorted(source.rglob("*")):
        if not file.is_file() or file.suffix == ".tmp":
            continue
        target = destination / file.relative_to(source)
        if target.exists():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_name(target.name + ".tmp")
        shutil.copyfile(file, partial)
        partial.replace(target)
        copied += 1
    return copied
