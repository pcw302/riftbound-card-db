"""TCGplayer prices from tcgcsv.com: download, validate, build prices.db, look up. No network:
a fake tcgcsv answers through httpx.MockTransport."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

from conftest import make_card, write_raw
from riftbound_card_db.catalog.build import build_db
from riftbound_card_db.catalog.checks import validate_raw
from riftbound_card_db.catalog.prices import (
    TCGCSV_URL,
    USER_AGENT,
    build_prices,
    card_prices,
    fetch_prices,
    price_info,
    read_raw_prices,
)
from riftbound_card_db.errors import PipelineError

# Group 1 prices c1 (tcgplayer 1001) in both finishes and c2 (1002) only in foil.
# c3 (1003) has no price; c4 has no TCGplayer id at all.
PRICES = {
    1: [
        {"productId": 1001, "subTypeName": "Normal", "marketPrice": 0.25, "lowPrice": 0.1, "midPrice": 0.3, "highPrice": 2.0},
        {"productId": 1001, "subTypeName": "Foil", "marketPrice": 3.5, "lowPrice": 2.0, "midPrice": 4.0, "highPrice": 9.0},
        {"productId": 1002, "subTypeName": "Foil", "marketPrice": 120.0, "lowPrice": 99.0, "midPrice": 130.0, "highPrice": 200.0},
    ],
    2: [{"productId": 9999, "subTypeName": "Normal", "marketPrice": None, "lowPrice": None, "midPrice": None, "highPrice": None}],
}


def fake_tcgcsv(prices: dict[int, list[dict[str, object]]] = PRICES, seen: list[httpx.Request] | None = None) -> httpx.Client:
    def answer(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        path = request.url.path
        if path == "/last-updated.txt":
            return httpx.Response(200, text="2026-10-21T20:05:22+0000\n")
        if path == "/tcgplayer/89/groups":
            return httpx.Response(200, json={"success": True, "results": [{"groupId": g} for g in prices]})
        group = int(path.split("/")[3])
        return httpx.Response(200, json={"success": True, "results": prices[group]})

    return httpx.Client(base_url=TCGCSV_URL, transport=httpx.MockTransport(answer), headers={"User-Agent": USER_AGENT})


@pytest.fixture
def catalog_db(tmp_path: Path) -> Path:
    cards = [make_card(1), make_card(2), make_card(3), make_card(4, tcgplayer_id=None)]
    path = tmp_path / "catalog.db"
    build_db(validate_raw(write_raw(tmp_path / "raw", cards)), path)
    return path


@pytest.fixture
def prices_db(tmp_path: Path) -> Path:
    path = tmp_path / "prices.db"
    build_prices(fetch_prices(tmp_path / "raw_prices", fake_tcgcsv()), path)
    return path


def test_fetch_keeps_the_replies_and_a_manifest(tmp_path: Path) -> None:
    seen: list[httpx.Request] = []
    raw_dir = fetch_prices(tmp_path / "raw_prices", fake_tcgcsv(seen=seen))
    assert sorted(p.name for p in (raw_dir / "prices").iterdir()) == ["1.json", "2.json"]
    manifest = json.loads((raw_dir / "manifest.json").read_text())
    assert manifest["tcgcsv_updated"] == "2026-10-21T20:05:22+0000"
    assert set(manifest["files"]) == {"groups.json", "prices/1.json", "prices/2.json"}
    assert all(request.headers["user-agent"] == USER_AGENT for request in seen)  # tcgcsv needs one


def test_build_and_look_up(prices_db: Path, catalog_db: Path) -> None:
    found = card_prices(prices_db, catalog_db, ["c1", "c2", "c3", "c4", "c1"])
    assert set(found) == {"c1", "c2"}  # c3 has no price, c4 no TCGplayer id: no guesses
    c1, c2 = found["c1"], found["c2"]
    assert (c1.for_finish("normal"), c1.for_finish("foil")) == (0.25, 3.5)
    assert c1.finishes["foil"].high == 9.0 and c1.default_finish == "normal"
    # c2 is only sold in foil: a copy recorded as normal can only really be foil.
    assert (c2.for_finish("normal"), c2.default_finish) == (120.0, "foil")
    assert c1.url == "https://www.tcgplayer.com/product/1001"
    info = price_info(prices_db)
    assert info is not None and info.updated == datetime(2026, 10, 21, 20, 5, 22, tzinfo=timezone.utc)


def test_no_prices_yet_is_not_an_error(tmp_path: Path, catalog_db: Path) -> None:
    assert card_prices(tmp_path / "missing.db", catalog_db, ["c1"]) == {}
    assert price_info(tmp_path / "missing.db") is None


def test_stale_prices(prices_db: Path) -> None:
    info = price_info(prices_db)
    assert info is not None
    assert not info.is_stale(info.updated + timedelta(days=6))
    assert info.is_stale(info.updated + timedelta(days=8))


def test_an_edited_raw_file_is_refused(tmp_path: Path) -> None:
    raw_dir = fetch_prices(tmp_path / "raw_prices", fake_tcgcsv())
    (raw_dir / "prices" / "1.json").write_text('{"results": []}')
    with pytest.raises(PipelineError, match="doesn't match manifest.json"):
        read_raw_prices(raw_dir)


@pytest.mark.parametrize(
    ("rows", "message"),
    [
        ([{"productId": 1, "subTypeName": "Etched", "marketPrice": 1.0}], "unknown finish 'Etched'"),
        ([{"productId": 1, "subTypeName": "Normal", "marketPrice": "1.00"}], "should be a number"),
        ([{"subTypeName": "Normal"}], "no numeric productId"),
        ([], "no prices at all"),
    ],
)
def test_bad_downloads_fail_loudly(tmp_path: Path, rows: list[dict[str, object]], message: str) -> None:
    raw_dir = fetch_prices(tmp_path / "raw_prices", fake_tcgcsv({1: rows}))
    with pytest.raises(PipelineError, match=message):
        build_prices(raw_dir, tmp_path / "prices.db")


def test_a_much_shorter_price_list_is_refused(tmp_path: Path, prices_db: Path) -> None:
    short = fetch_prices(tmp_path / "raw_prices", fake_tcgcsv({1: PRICES[1][:1]}))
    with pytest.raises(PipelineError, match="much fewer") as error:
        build_prices(short, prices_db)
    assert "--allow-shrink" in error.value.fix
    assert build_prices(short, prices_db, allow_shrink=True) == 1


def test_unreachable_tcgcsv_says_how_to_fix(tmp_path: Path) -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no network")

    client = httpx.Client(base_url=TCGCSV_URL, transport=httpx.MockTransport(fail))
    with pytest.raises(PipelineError, match="Could not reach tcgcsv.com") as error:
        fetch_prices(tmp_path / "raw_prices", client)
    assert "internet connection" in error.value.fix


def test_an_empty_reply_is_explained(tmp_path: Path) -> None:
    # What tcgcsv sends to a client without a User-Agent.
    client = httpx.Client(base_url=TCGCSV_URL, transport=httpx.MockTransport(lambda r: httpx.Response(200, text="")))
    with pytest.raises(PipelineError, match="isn't JSON"):
        fetch_prices(tmp_path / "raw_prices", client)
