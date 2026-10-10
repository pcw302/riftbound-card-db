"""Building data/catalog.db: contents, reproducibility, and safety when validation fails."""

import sqlite3
from pathlib import Path
from typing import Any

import pytest

from conftest import make_card, write_raw
from riftbound_card_db.catalog.build import build_db
from riftbound_card_db.catalog.checks import validate_raw
from riftbound_card_db.cli import main


def dump(db_path: Path) -> list[tuple[Any, ...]]:
    """Every row of every catalog table (build_info has a timestamp, so it's left out)."""
    con = sqlite3.connect(db_path)
    rows: list[tuple[Any, ...]] = []
    for table in ("sets", "cards", "card_domains", "card_tags"):
        rows += con.execute(f"SELECT * FROM {table} ORDER BY 1, 2").fetchall()
    con.close()
    return rows


def test_build_contents(valid_raw: Path, tmp_path: Path) -> None:
    db = tmp_path / "catalog.db"
    build_db(validate_raw(valid_raw), db)
    con = sqlite3.connect(db)
    assert con.execute("SELECT count(*) FROM cards").fetchone() == (3,)
    assert con.execute("SELECT domain FROM card_domains WHERE card_id='c1'").fetchall() == [("Fury",)]
    assert con.execute("SELECT card_count FROM build_info").fetchone() == (3,)


def test_same_raw_gives_same_database(valid_raw: Path, tmp_path: Path) -> None:
    build_db(validate_raw(valid_raw), tmp_path / "a.db")
    build_db(validate_raw(valid_raw), tmp_path / "b.db")
    assert dump(tmp_path / "a.db") == dump(tmp_path / "b.db")


def test_failed_validation_leaves_existing_database_alone(valid_raw: Path, tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    assert main(["--data-dir", str(data_dir), "build", "--raw", str(valid_raw)]) == 0
    before = dump(data_dir / "catalog.db")

    bad = write_raw(tmp_path / "bad", [make_card(1, **{"classification.rarity": "Mythic"})])
    assert main(["--data-dir", str(data_dir), "build", "--raw", str(bad)]) == 1
    assert dump(data_dir / "catalog.db") == before


def test_update_from_snapshot(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    data_dir = tmp_path / "data"
    write_raw(data_dir / "snapshot", [make_card(1), make_card(2), make_card(3)])
    assert main(["--data-dir", str(data_dir), "update", "--source", "snapshot", "--catalog-only"]) == 0
    assert (data_dir / "catalog.db").is_file()
    assert "OK: 3 cards in 1 sets" in capsys.readouterr().out


def test_no_raw_data_gives_clear_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--data-dir", str(tmp_path), "build"]) == 1
    err = capsys.readouterr().err
    assert "No downloaded data" in err
    assert "Suggested fix" in err
