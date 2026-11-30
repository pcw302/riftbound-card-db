"""The admin page's database schema graph (admin/schema.py), read from real built databases."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import fake_tcgcsv, make_card, write_raw
from riftbound_card_db.admin import schema
from riftbound_card_db.catalog.build import build_db
from riftbound_card_db.catalog.checks import validate_raw
from riftbound_card_db.catalog.prices import build_prices, fetch_prices
from riftbound_card_db.collection import db
from riftbound_card_db.errors import PipelineError
from riftbound_card_db.paths import DataPaths
from riftbound_card_db.web.app import create_app
from web_helpers import FakeGoogle, make_config, sign_in


@pytest.fixture
def paths(tmp_path: Path) -> DataPaths:
    """All three databases, built the way the app builds them."""
    paths = DataPaths(tmp_path)
    build_db(validate_raw(write_raw(tmp_path / "raw", [make_card(1)])), paths.catalog_db)
    build_prices(fetch_prices(tmp_path / "raw_prices", fake_tcgcsv()), paths.prices_db)
    db.connect(paths.collection_db).close()
    return paths


def test_every_table_and_link_is_read(paths: DataPaths) -> None:
    tables, links, missing = schema.read_schema(paths)
    names = {(t.database, t.name) for t in tables}
    assert {("catalog.db", "cards"), ("collection.db", "users"), ("prices.db", "prices")} <= names
    assert missing == []
    # Every hand-listed link between files names columns that exist (else it would be dropped).
    assert sum(1 for link in links if not link.enforced) == len(schema.CROSS_FILE_LINKS)
    assert any(l.enforced and (l.from_table, l.from_column, l.to_table) == ("scans", "user_id", "users") for l in links)


def test_layout_puts_every_line_between_neighbours(paths: DataPaths) -> None:
    graph = schema.schema_layout(paths)
    assert len(graph.boxes) == len(schema.read_schema(paths)[0])
    step = schema.BOX_WIDTH + schema.GAP_X
    columns = {(b.table.database, b.table.name): (b.x - schema.MARGIN) // step for b in graph.boxes}
    _, links, _ = schema.read_schema(paths)
    for link in links:  # so no line has to pass behind a box in a column between
        gap = abs(columns[(link.from_database, link.from_table)] - columns[(link.to_database, link.to_table)])
        assert gap <= 1, link
    # Boxes in a column never overlap.
    for a in graph.boxes:
        for b in graph.boxes:
            if a is not b and a.x == b.x:
                assert a.y + a.height <= b.y or b.y + b.height <= a.y


def test_a_missing_file_is_listed_and_its_links_left_out(paths: DataPaths) -> None:
    paths.prices_db.unlink()
    tables, links, missing = schema.read_schema(paths)
    assert missing == ["prices.db"]
    assert all(link.to_database != "prices.db" for link in links)


def test_a_damaged_file_is_a_pipeline_error(paths: DataPaths) -> None:
    paths.prices_db.write_bytes(b"not a database" * 100)
    with pytest.raises(PipelineError, match="Couldn't read the tables"):
        schema.read_schema(paths)


def test_admin_page_draws_the_schema(tmp_path: Path, google: FakeGoogle, paths: DataPaths) -> None:
    client = TestClient(create_app(make_config(tmp_path), login=google))
    sign_in(client)
    db.set_admin(db.connect(paths.collection_db), "alex", True)
    text = client.get("/admin").text
    assert 'aria-label="Database schema"' in text and '<svg class="schema"' in text
    assert ">collection_entries</text>" in text and "scan_cards.chosen_id → cards.id" in text
    paths.prices_db.write_bytes(b"damaged" * 100)  # one bad file breaks only this section
    damaged = client.get("/admin")
    assert damaged.status_code == 200 and "Couldn&#39;t read the tables" in damaged.text


def test_reading_the_schema_never_changes_a_file(paths: DataPaths) -> None:
    before = {p: p.read_bytes() for p in (paths.catalog_db, paths.collection_db, paths.prices_db)}
    schema.schema_layout(paths)
    assert before == {p: p.read_bytes() for p in before}
