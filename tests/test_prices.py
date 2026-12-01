"""TCGplayer prices from tcgcsv.com: download, validate, build prices.db, look up. No network:
a fake tcgcsv answers through httpx.MockTransport."""

import json
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

from conftest import PRICES, fake_tcgcsv, make_card, product, write_raw
from riftbound_card_db.catalog.build import build_db
from riftbound_card_db.catalog.checks import validate_raw
from riftbound_card_db.catalog.prices import (
    TCGCSV_URL,
    USER_AGENT,
    CardPrice,
    CatalogCard,
    FinishPrice,
    Product,
    build_prices,
    card_prices,
    fetch_prices,
    finish_for,
    match_products,
    price_info,
    printed_number,
    read_raw_prices,
)
from riftbound_card_db.errors import PipelineError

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
    assert set(manifest["files"]) == {"groups.json", "prices/1.json", "prices/2.json", "products/1.json", "products/2.json"}
    assert all(request.headers["user-agent"] == USER_AGENT for request in seen)  # tcgcsv needs one


def test_build_and_look_up(prices_db: Path, catalog_db: Path) -> None:
    found = card_prices(prices_db, catalog_db, ["c1", "c2", "c3", "c4", "c1"])
    assert set(found) == {"c1", "c2"}  # c3 has no price, c4 no TCGplayer id: no guesses
    c1, c2 = found["c1"], found["c2"]
    assert (c1.for_finish("normal"), c1.for_finish("foil")) == (0.25, 3.5)
    assert c1.finishes["foil"].high == 9.0 and c1.finish_for("normal") == "normal" and c1.finish_for("foil") == "foil"
    # c2 is only sold in foil: a copy recorded as normal can only really be foil.
    assert (c2.for_finish("normal"), c2.finish_for("normal")) == (120.0, "foil")  # only sold in foil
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
    assert build_prices(short, prices_db, allow_shrink=True).prices == 1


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


def test_finish_for_is_the_one_finish_rule() -> None:
    normal_only = CardPrice("1", {"normal": FinishPrice(0.1, None, None)})
    foil_only = CardPrice("2", {"foil": FinishPrice(5.0, None, None)})
    prices = {"n": normal_only, "f": foil_only}
    # `scan --foil` used to save a normal-only card as foil; now it's saved as it's sold.
    assert finish_for(prices, "n", "foil") == "normal"
    assert finish_for(prices, "f", "normal") == "foil"
    assert finish_for(prices, "unpriced", "foil") == "foil"  # no price: nothing to correct it with
    assert finish_for(prices, None, "foil") == "foil"  # a skipped card


# --- Filling TCGplayer ids the catalog lacks (by set and printed number) ---------------------


def test_a_card_without_a_tcgplayer_id_gets_one_by_its_printed_number(tmp_path: Path, catalog_db: Path) -> None:
    # c4 (tst-004-003) has no TCGplayer id; tcgcsv lists product 1004 as TST 004/003, priced.
    prices = {1: PRICES[1] + [{"productId": 1004, "subTypeName": "Normal", "marketPrice": 0.5}]}
    products = {1: [product(1001, "001/003"), product(1004, "004/003"), product(5000, None)]}
    raw_dir = fetch_prices(tmp_path / "raw_prices", fake_tcgcsv(prices, products=products))
    built = build_prices(raw_dir, tmp_path / "prices.db", catalog_db=catalog_db)
    assert built.matches.filled == {"c4": "1004"} and built.matches.unmatched == []
    found = card_prices(tmp_path / "prices.db", catalog_db, ["c1", "c4"])
    assert found["c4"].for_finish("normal") == 0.5 and found["c4"].url.endswith("/1004")
    assert found["c1"].tcgplayer_id == "1001"  # the catalog's own id is untouched


def test_without_the_catalog_or_product_files_prices_still_build(tmp_path: Path, catalog_db: Path) -> None:
    raw_dir = fetch_prices(tmp_path / "raw_prices", fake_tcgcsv())
    assert build_prices(raw_dir, tmp_path / "prices.db").matches.filled == {}  # no catalog given
    # A download from before product lists were fetched: no products/ files, nothing filled.
    shutil.rmtree(raw_dir / "products")
    manifest = json.loads((raw_dir / "manifest.json").read_text())
    manifest["files"] = {k: v for k, v in manifest["files"].items() if not k.startswith("products/")}
    (raw_dir / "manifest.json").write_text(json.dumps(manifest))
    built = build_prices(raw_dir, tmp_path / "prices.db", catalog_db=catalog_db)
    assert built.matches.filled == {} and [m.card.id for m in built.matches.unmatched] == ["c4"]
    assert "c4" not in card_prices(tmp_path / "prices.db", catalog_db, ["c4"])


def card(card_id: str, number: str, tcgplayer_id: str | None = None, set_id: str = "VEN") -> CatalogCard:
    return CatalogCard(card_id, f"Card {card_id}", set_id, f"{set_id.lower()}-{number}-166", tcgplayer_id)


def test_only_an_exact_unique_unused_match_is_taken() -> None:
    products = [
        Product("10", "VEN", "084/166"), Product("11", "VEN", "084a/166"),  # plain and alternate art
        Product("20", "VEN", "090/166"), Product("21", "VEN", "090/166"),  # two products, one number
        Product("30", "VEN", "100/166"),  # already the TCGplayer id of card "x"
        Product("40", "SFD", "120/166"),  # right number, other set
        Product("11", "VEN", "084a/166"),  # listed twice (two groups): still one product
    ]
    cards = [card("a", "084"), card("b", "084a"), card("c", "090"), card("x", "100", "30"),
             card("d", "100"), card("e", "120"), card("f", "130")]
    matches = match_products(cards, products)
    assert matches.filled == {"a": "10", "b": "11"}
    reasons = {m.card.id: m.reason for m in matches.unmatched}
    assert reasons == {
        "c": "2 TCGplayer products share its number",
        "d": "its TCGplayer product 30 belongs to another card",
        "e": "no TCGplayer product with its set and number",
        "f": "no TCGplayer product with its set and number",
    }


def test_printed_number() -> None:
    assert printed_number("ven-084a-166") == "084a/166"
    assert printed_number("ven-sp1-006") == "sp1/006"
    assert printed_number("sfd-t03") == "t03"
